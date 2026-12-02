#!/usr/bin/env python3
"""Compile a disposable linked-source probe and exercise both real pinned SDKs.

Only synthetic loopback requests; does not change production/provider tests.
Reports SDK/adaptor transport, NOT Native UI or real-service compatibility.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

PROGRAM = r'''
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services.Ai;

var checks = new List<object>();
var ok = true;
var clean = false;
var psi = new ProcessStartInfo(args[0]) { UseShellExecute = false, RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true };
foreach (var value in new[] { "-I", "-X", "utf8", args[1], "--report", args[2], "--ready-file", args[3], "--delay-seconds", "0.5" }) psi.ArgumentList.Add(value);
using var server = Process.Start(psi)!;
int serverPid = server.Id;
string stage = "server-start";
async Task<JsonElement> Read() => JsonSerializer.Deserialize<JsonElement>((await server.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(10)))!);
async Task<JsonElement> Control(string command, string? mode = null) {
    await server.StandardInput.WriteLineAsync(mode is null ? JsonSerializer.Serialize(new { command }) : JsonSerializer.Serialize(new { command, mode }));
    await server.StandardInput.FlushAsync();
    return await Read();
}
try {
    var ready = await Read();
    if (ready.GetProperty("host").GetString() != "127.0.0.1") throw new Exception();
    string origin = ready.GetProperty("anthropicBase").GetString()!;
    foreach (var protocol in new[] { AiProtocolKind.OpenAiCompatible, AiProtocolKind.Anthropic }) {
        IAiProvider provider = protocol == AiProtocolKind.Anthropic ? new AnthropicProvider() : new OpenAiCompatibleProvider();
        var settings = new AiProviderSettings(protocol, protocol == AiProtocolKind.Anthropic ? origin : origin + "/v1", "synthetic-model", "synthetic-only-not-a-secret", AllowLoopbackHttp: true);
        foreach (string mode in new[] { "success", "delayed", "no-usage", "output-limit", "refusal", "stream-error", "disconnect", "redirect", "cancel" }) {
            stage = protocol + ":" + mode;
            await Control("mode", mode == "cancel" ? "delayed" : mode);
            using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(8));
            var result = new List<AiProviderEvent>();
            await foreach (var item in provider.StreamAsync(settings, new("Synthetic summary instruction with example [M000001] (not evidence).", "Synthetic summary evidence: {\"refId\":\"M000073\"}", 128), cts.Token)) {
                result.Add(item);
                if (mode == "cancel" && item.Kind == AiProviderEventKind.TextDelta) cts.Cancel();
            }
            var terminal = result.LastOrDefault();
            var expected = mode switch {
                "output-limit" => AiProviderFinishReason.OutputLimit,
                "refusal" => AiProviderFinishReason.Refused,
                "stream-error" => AiProviderFinishReason.Error,
                "disconnect" => AiProviderFinishReason.Interrupted,
                "redirect" => AiProviderFinishReason.Error,
                "cancel" => AiProviderFinishReason.Cancelled,
                _ => AiProviderFinishReason.Completed
            };
            string text = string.Concat(result.Select(e => e.Text));
            bool passed = terminal is not null && terminal.FinishReason == expected && result.Count(e => e.Kind == AiProviderEventKind.Finished) == 1 &&
                (mode != "no-usage" || terminal.Usage is null) &&
                (mode != "stream-error" || terminal.ErrorCode == AiProviderErrorCode.RateLimited) &&
                (mode != "redirect" || terminal.ErrorCode == AiProviderErrorCode.ProtocolError) &&
                ((mode is "redirect" or "stream-error") || (text.Contains("[M000073]") && !text.Contains("[M000001]")));
            checks.Add(new { protocol = protocol.ToString(), mode, status = passed ? "passed" : "failed", finish = terminal?.FinishReason.ToString(), expected = expected.ToString(), textDeltas = result.Count(e => e.Kind == AiProviderEventKind.TextDelta), usagePresent = terminal?.Usage is not null });
            ok &= passed;
        }
    }
    stage = "server-observations";
    JsonElement observed = default;
    for (int attempt = 0; attempt < 60; attempt++) {
        observed = (await Control("status")).GetProperty("report");
        if (observed.GetProperty("activeRequests").GetInt32() == 0) break;
        await Task.Delay(20);
    }
    bool observations = observed.GetProperty("requestCount").GetInt32() == 18 && observed.GetProperty("redirectTargetCount").GetInt32() == 0 &&
        observed.GetProperty("peerDisconnectedCount").GetInt32() >= 2 && observed.GetProperty("requests").EnumerateArray().All(request =>
            request.GetProperty("allowlistPassed").GetBoolean() && request.GetProperty("authenticationPassed").GetBoolean() &&
            request.GetProperty("refs").EnumerateArray().Select(r => r.GetString()).SequenceEqual(new[] { "M000073" }));
    checks.Add(new { id = "server-observations", status = observations ? "passed" : "failed", requests = observed.GetProperty("requestCount").GetInt32(), redirectTargetHits = observed.GetProperty("redirectTargetCount").GetInt32(), peerDisconnects = observed.GetProperty("peerDisconnectedCount").GetInt32() });
    ok &= observations;
} catch {
    ok = false;
    checks.Add(new { id = stage, status = "failed", code = "SYNTHETIC_SDK_PROBE_FAILURE" });
} finally {
    try {
        if (!server.HasExited) {
            await server.StandardInput.WriteLineAsync("{\"command\":\"shutdown\"}");
            await server.StandardInput.FlushAsync();
            server.StandardInput.Close();
            await server.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(15));
        }
        clean = server.ExitCode == 0;
    } catch {
        if (!server.HasExited) { server.Kill(); await server.WaitForExitAsync(); }
    }
}
ok &= clean;
var report = new { schemaVersion = 1, syntheticOnly = true, ok, serverPid, naturalServerExit = clean, checks,
    unverified = new[] { "Native UI", "real service compatibility", "production packaged provider integration" } };
await File.WriteAllTextAsync(args[4], JsonSerializer.Serialize(report, new JsonSerializerOptions { WriteIndented = true }), new UTF8Encoding(false));
Console.WriteLine(JsonSerializer.Serialize(new { ok, report = args[4] }));
return ok ? 0 : 1;
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test-directory", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    run = Path(args.test_directory).resolve()
    if run.exists() or not run.parent.is_dir():
        parser.error("new test directory with existing parent required")
    run.mkdir()
    project = ET.parse(root / "src/NativeApp/WeChat-History.csproj")
    versions = {ref.get("Include"): ref.get("Version") for ref in project.findall(".//PackageReference")}
    references = "".join('<PackageReference Include="' + name + '" Version="' + versions[name] + '"/>' for name in ("OpenAI", "Anthropic"))
    linked = ["Models/AiProviderModels.cs"] + ["Services/Ai/" + file for file in ("IAiProvider.cs", "AiProviderSecurity.cs", "OpenAiCompatibleProvider.cs", "AnthropicProvider.cs")]
    includes = "".join('<Compile Include="' + escape(str(root / "src/NativeApp" / file)) + '" Link="' + file + '"/>' for file in linked)
    (run / "Probe.csproj").write_text('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net10.0</TargetFramework><OutputType>Exe</OutputType><ImplicitUsings>enable</ImplicitUsings><Nullable>enable</Nullable><NuGetAudit>false</NuGetAudit></PropertyGroup><ItemGroup>' + references + includes + '</ItemGroup></Project>', encoding="utf-8")
    (run / "Program.cs").write_text(PROGRAM, encoding="utf-8")
    # No inherited credential/config variables; restore uses the explicit project cache.
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432") if key in os.environ}
    for key, child in (("USERPROFILE", "home"), ("HOME", "home"), ("APPDATA", "roaming"), ("LOCALAPPDATA", "local")):
        (run / child).mkdir(exist_ok=True)
        env[key] = str(run / child)
    env.update(DOTNET_CLI_HOME=str(run / "dotnet-home"), DOTNET_SKIP_FIRST_TIME_EXPERIENCE="1", DOTNET_NOLOGO="1")
    dotnet = root / ".tools/dotnet/dotnet.exe"
    command = [str(dotnet), "restore", str(run / "Probe.csproj"), "--packages", str(root / ".tools/packages"), "--source", str(root / ".tools/packages"), "-p:NuGetAudit=false", "--nologo"]
    code = subprocess.run(command, cwd=root, env=env, timeout=120).returncode
    if code:
        return code
    code = subprocess.run([str(dotnet), "build", str(run / "Probe.csproj"), "--no-restore", "--nologo"], cwd=root, env=env, timeout=120).returncode
    if code:
        return code
    try:
        code = subprocess.run([str(dotnet), str(run / "bin/Debug/net10.0/Probe.dll"), sys.executable, str(root / "scripts/ai_test_server.py"), str(run / "server-report.json"), str(run / "server-ready.json"), str(run / "report.json")], cwd=root, env=env, timeout=90).returncode
    except subprocess.TimeoutExpired:
        # Probe owns and bounds its server; unexpected driver timeout is failure.
        print('{"ok":false,"code":"SDK_PROBE_TIMEOUT"}')
        return 1
    if (run / "report.json").exists():
        report = json.loads((run / "report.json").read_text(encoding="utf-8-sig"))
        report["providerSourceSha256"] = {file: hashlib.sha256((root / "src/NativeApp" / file).read_bytes()).hexdigest() for file in linked}
        report["packageVersions"] = {name: versions[name] for name in ("OpenAI", "Anthropic")}
        report["scriptExitCode"] = code
        (run / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())

using System.Globalization;
using System.Net;
using System.Security;
using System.Text;
using System.Text.RegularExpressions;
using WechatMemory.NativeApp.Models;

namespace WechatMemory.NativeApp.Services.Ai;

/// <summary>Builds a portable, non-executable Markdown copy and commits it atomically.</summary>
public sealed class AiResultExporter
{
    private static readonly UTF8Encoding StrictUtf8 = new(false, true);
    private static readonly Regex ScriptStyle = new("<(script|style)\\b[^>]*>.*?</\\1\\s*>", RegexOptions.IgnoreCase | RegexOptions.Singleline | RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex HtmlComments = new("<!--.*?-->", RegexOptions.Singleline | RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex HtmlDeclarations = new("<(?:!|\\?)[^<>]*>", RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex HtmlTags = new("</?[A-Za-z][^<>]*>", RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex MarkdownImage = new("!\\[(?:\\\\.|[^\\]])*\\]\\((?:<[^>]*>|[^)]*)\\)", RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex UnsafeMarkdownLink = new("\\[(?<label>(?:\\\\.|[^\\]])*)\\]\\(\\s*(?:javascript|vbscript|data|file):(?:[^()]|\\([^()]*\\))*\\)", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex MarkdownLink = new("\\[(?<label>(?:\\\\.|[^\\]])*)\\]\\((?<destination><[^>]*>|[^\\s)]*)(?:\\s+[\\\"'][^)]*[\\\"'])?\\)", RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex ReferenceDefinition = new("(?im)^\\s*\\[[^\\]]+\\]:\\s*\\S+.*$", RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex ReferenceUse = new("\\[(?<label>[^\\]]+)\\]\\[[^\\]]*\\]", RegexOptions.CultureInvariant | RegexOptions.Compiled);
    private static readonly Regex DangerousBareUri = new("(?i)\\b(?:javascript|vbscript|data|file):[^\\s)\\]]+", RegexOptions.CultureInvariant | RegexOptions.Compiled);

    public string BuildMarkdown(AiScopeSnapshot scope, AiTaskResult result)
    {
        ArgumentNullException.ThrowIfNull(scope);
        ArgumentNullException.ThrowIfNull(result);
        if (result.Paragraphs.Length > AiBudgets.MaxResultParagraphs)
            throw BudgetError("结果段落数超过导出安全上限。");

        var output = new StringBuilder(Math.Min(result.PlainText.Length + 1024, AiBudgets.MaxExportBytes));
        output.AppendLine("# AI 助手结果");
        output.AppendLine();
        output.Append("- 任务：").AppendLine(TaskLabel(result.Task));
        output.Append("- 来源：").AppendLine(SourceLabel(scope.Manifest.Source));
        output.Append("- 会话：").AppendLine(EscapeMetadata(scope.Manifest.Conversation.Title));
        output.Append("- 日期：").AppendLine(scope.Manifest.StartDate is null && scope.Manifest.EndDate is null
            ? "全部日期"
            : $"{scope.Manifest.StartDate ?? "不限"} 至 {scope.Manifest.EndDate ?? "不限"}（含首尾）");
        output.Append("- 范围：").Append(scope.Manifest.TotalMessages.ToString("N0", CultureInfo.InvariantCulture))
            .Append(" 条消息，").Append(scope.Manifest.TextBytes.ToString("N0", CultureInfo.InvariantCulture)).AppendLine(" 字节");
        if (!scope.Manifest.Coverage.Complete)
            output.AppendLine("- 覆盖：解析不完整；结论可能遗漏部分复杂消息。");
        else if (!scope.Manifest.Coverage.Warnings.IsEmpty)
            output.AppendLine("- 覆盖：范围读取完整，但存在解析提示。");

        bool completed = result.State == AiRunState.Completed && result.IsComplete && !result.OutputTruncated;
        if (!completed)
        {
            output.AppendLine();
            output.AppendLine("> **未完成草稿**：此结果可能不完整，不能视为已完成的全范围分析。");
        }
        if (result.OutputTruncated)
            output.AppendLine("> **输出达到长度上限**：后续内容未生成或未纳入结果。");
        foreach (string warning in scope.Manifest.Coverage.Warnings.Concat(result.Warnings).Distinct(StringComparer.Ordinal))
        {
            if (string.IsNullOrWhiteSpace(warning)) continue;
            output.Append("- 提示：").AppendLine(EscapeMetadata(warning));
        }

        output.AppendLine();
        output.AppendLine("## 结果");
        output.AppendLine();
        var footnotes = new Dictionary<string, int>(StringComparer.Ordinal);
        int index = 0, measuredChars = 0;
        long measuredBytes = 0;
        foreach (var paragraph in result.Paragraphs)
        {
            string safeText = SanitizeMarkdown(paragraph.Text);
            if (!paragraph.IsVerified)
            {
                output.Append("> **未核实**：").AppendLine(EscapeMetadata(paragraph.VerificationNotice ?? "该段没有可核验的有效引用。"));
                output.AppendLine();
            }
            output.AppendLine(safeText);
            if (paragraph.IsVerified)
            {
                foreach (string refId in paragraph.RefIds.Distinct(StringComparer.Ordinal))
                {
                    if (!scope.RefIds.Contains(refId, StringComparer.Ordinal))
                        throw new WorkerException(AiErrorCodes.InvalidReference, "导出引用不属于当前冻结范围。");
                    if (!footnotes.TryGetValue(refId, out int number))
                    {
                        number = footnotes.Count + 1;
                        footnotes.Add(refId, number);
                    }
                    output.Append(" [来源 ").Append(number.ToString(CultureInfo.InvariantCulture)).Append(']');
                }
                output.AppendLine();
            }
            if (++index < result.Paragraphs.Length) output.AppendLine();
            EnsureWithinBudget(output, ref measuredChars, ref measuredBytes);
        }

        if (footnotes.Count > 0)
        {
            output.AppendLine();
            output.AppendLine("## 原文摘录");
            output.AppendLine();
            foreach (var entry in footnotes.OrderBy(pair => pair.Value))
            {
                var fragments = scope.GetFragments(entry.Key);
                if (fragments.IsEmpty) throw new WorkerException(AiErrorCodes.InvalidReference, "导出引用已失效。");
                var first = fragments[0];
                string excerpt = string.Concat(fragments.Select(fragment => fragment.Content));
                if (scope.Manifest.IncludeTranscripts)
                {
                    string transcript = string.Concat(fragments.Select(fragment => fragment.Transcript ?? ""));
                    if (transcript.Length > 0) excerpt += "\n转写：" + transcript;
                }
                output.Append("### 来源 ").Append(entry.Value.ToString(CultureInfo.InvariantCulture)).AppendLine();
                output.Append("- 时间：").AppendLine(EscapeMetadata(first.Timestamp));
                output.Append("- 发送者：").AppendLine(EscapeMetadata(first.Sender));
                output.Append("- 类型：").AppendLine(EscapeMetadata(first.Kind));
                output.AppendLine();
                output.AppendLine(SanitizeMarkdown(excerpt));
                output.AppendLine();
                EnsureWithinBudget(output, ref measuredChars, ref measuredBytes);
            }
        }

        string markdown = output.ToString().Replace("\r\n", "\n", StringComparison.Ordinal);
        if (StrictUtf8.GetByteCount(markdown) > AiBudgets.MaxExportBytes)
            throw BudgetError("Markdown 导出超过 2 MiB，未写入部分文件。");
        return markdown;
    }

    /// <summary>
    /// Writes into a same-directory temporary file and atomically moves/replaces it. Existing files
    /// are never replaced unless the caller has confirmed the picker overwrite prompt.
    /// </summary>
    public async Task<long> SaveAtomicallyAsync(
        string destinationPath,
        string markdown,
        bool overwriteConfirmed = false,
        CancellationToken cancellationToken = default)
    {
        if (string.IsNullOrWhiteSpace(destinationPath)) throw new ArgumentException("必须选择 Markdown 文件路径。", nameof(destinationPath));
        ArgumentNullException.ThrowIfNull(markdown);
        byte[] bytes;
        try { bytes = StrictUtf8.GetBytes(markdown); }
        catch (EncoderFallbackException) { throw new WorkerException(AiErrorCodes.ScopeProtocolError, "Markdown 内容包含无效 Unicode 文本。"); }
        if (bytes.LongLength > AiBudgets.MaxExportBytes)
            throw BudgetError("Markdown 导出超过 2 MiB，未写入文件。");

        string fullPath;
        try { fullPath = Path.GetFullPath(destinationPath); }
        catch (Exception e) when (e is ArgumentException or NotSupportedException or PathTooLongException)
        { throw new IOException("选择的 Markdown 路径无效。", e); }
        string directory = Path.GetDirectoryName(fullPath) ?? throw new IOException("选择的 Markdown 路径无效。");
        if (!Directory.Exists(directory)) throw new DirectoryNotFoundException("保存目录不存在。");
        if (Directory.Exists(fullPath)) throw new IOException("目标路径是文件夹，不能保存 Markdown。");
        if (File.Exists(fullPath) && !overwriteConfirmed) throw new IOException("目标文件已存在；只有确认覆盖后才能替换。");

        string tempPath = Path.Combine(directory, "." + Path.GetFileName(fullPath) + "." + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            cancellationToken.ThrowIfCancellationRequested();
            await using (var stream = new FileStream(tempPath, FileMode.CreateNew, FileAccess.Write, FileShare.None,
                bufferSize: 64 * 1024, options: FileOptions.Asynchronous | FileOptions.WriteThrough))
            {
                await stream.WriteAsync(bytes, cancellationToken).ConfigureAwait(false);
                await stream.FlushAsync(cancellationToken).ConfigureAwait(false);
                stream.Flush(flushToDisk: true);
            }
            cancellationToken.ThrowIfCancellationRequested();
            if (File.Exists(fullPath))
            {
                if (!overwriteConfirmed) throw new IOException("目标文件已存在；只有确认覆盖后才能替换。");
                File.Replace(tempPath, fullPath, destinationBackupFileName: null, ignoreMetadataErrors: true);
            }
            else
            {
                File.Move(tempPath, fullPath);
            }
            return bytes.LongLength;
        }
        catch (OperationCanceledException) { throw; }
        catch (WorkerException) { throw; }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or NotSupportedException or SecurityException)
        {
            throw new IOException("Markdown 文件未能安全保存；原有目标文件未被部分覆盖。", e);
        }
        finally
        {
            try { if (File.Exists(tempPath)) File.Delete(tempPath); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    /// <summary>Removes executable HTML, images and non-HTTP(S) Markdown links; keeps safe links as links.</summary>
    public static string SanitizeMarkdown(string untrustedMarkdown)
    {
        ArgumentNullException.ThrowIfNull(untrustedMarkdown);
        if (untrustedMarkdown.Length > AiBudgets.MaxResultChars)
            throw BudgetError("单段 Markdown 超出安全长度上限。");

        string safe = ScriptStyle.Replace(untrustedMarkdown, "");
        safe = HtmlComments.Replace(safe, "");
        safe = HtmlTags.Replace(safe, "");
        safe = MarkdownImage.Replace(safe, "");
        safe = UnsafeMarkdownLink.Replace(safe, "${label}");
        safe = MarkdownLink.Replace(safe, match =>
        {
            string label = match.Groups["label"].Value;
            string destination = match.Groups["destination"].Value.Trim();
            if (destination.Length >= 2 && destination[0] == '<' && destination[^1] == '>')
                destination = destination[1..^1];
            if (!IsSafeWebDestination(destination)) return label;
            return "[" + label + "](" + destination + ")";
        });
        safe = ReferenceDefinition.Replace(safe, "");
        safe = ReferenceUse.Replace(safe, "${label}");
        safe = DangerousBareUri.Replace(safe, "[危险链接已移除]");
        return safe;
    }

    private static bool IsSafeWebDestination(string destination) =>
        Uri.TryCreate(destination, UriKind.Absolute, out var uri) &&
        (uri.Scheme == Uri.UriSchemeHttps || uri.Scheme == Uri.UriSchemeHttp) &&
        !string.IsNullOrWhiteSpace(uri.Host) && string.IsNullOrEmpty(uri.UserInfo);

    private static string EscapeMetadata(string value) => SanitizeMarkdown(value)
        .Replace("\r", " ", StringComparison.Ordinal)
        .Replace("\n", " ", StringComparison.Ordinal)
        .Replace("|", "\\|", StringComparison.Ordinal);

    private static string TaskLabel(AiTaskKind task) => task switch
    {
        AiTaskKind.Summary => "总结聊天",
        AiTaskKind.Extraction => "提取信息",
        AiTaskKind.Question => "范围内问答",
        _ => "AI 任务",
    };

    private static string SourceLabel(string source) => source switch
    {
        "wechat4" => "当前微信数据源",
        "offline" => "离线导入",
        "demo" => "演示数据",
        _ => "本地数据源",
    };

    private static void EnsureWithinBudget(StringBuilder builder, ref int measuredChars, ref long measuredBytes)
    {
        if (builder.Length > AiBudgets.MaxExportBytes)
            throw BudgetError("Markdown 导出超过 2 MiB，未写入部分文件。");
        // Check only the complete text appended since the previous paragraph.
        // Re-encoding the entire accumulated document per paragraph was quadratic.
        measuredBytes += StrictUtf8.GetByteCount(builder.ToString(measuredChars, builder.Length - measuredChars));
        measuredChars = builder.Length;
        if (measuredBytes > AiBudgets.MaxExportBytes)
            throw BudgetError("Markdown 导出超过 2 MiB，未写入部分文件。");
    }

    private static WorkerException BudgetError(string message) => new(AiErrorCodes.BudgetExceeded, message);
}

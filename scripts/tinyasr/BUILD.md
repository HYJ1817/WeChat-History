# TinyASR local Windows x64 component

Source: https://github.com/dkaraush/tinyasr
Revision: `8bdecc4d2bdd3eb53f3c7961372f8b102ea86dd0`.
License: GPL-3.0-or-later, with the attached app-store additional permission.
This local evaluation component is not an approval to distribute a combined app.

`tinyasr-source.tar.gz` contains the exact upstream Cargo.toml, Rust sources, C
headers, README, and license files used to build the DLL. There are no Cargo
dependencies. The runtime.json inventory records their SHA-256 values and the
compiler tool version. Model weights are downloaded separately by the app only
after consent, from the revision pinned in `wechat_memory/tinyasr.py`.

To rebuild independently, install stable Rust with edition 2024 support for
`x86_64-pc-windows-msvc`, and Visual C++ build tools. Extract the source archive
into a fresh directory, change to that directory and run:

```powershell
cargo rustc --offline --release --target x86_64-pc-windows-msvc --features c-api --lib --target-dir build -- --crate-type cdylib
Get-ChildItem build\x86_64-pc-windows-msvc\release -Filter 'tinyasr*.dll' -Recurse
```

Copy the one resulting DLL as `tinyasr.dll`. Cargo may place an additional crate
type under `release/build/tinyasr/<hash>/out` rather than directly under release.
The C ABI must return version 10. A new build requires its own runtime.json hashes.
Identical binary bytes across different compilers or environments are not promised.

In the WeChat-History source tree, `scripts/tinyasr/Build-TinyAsr.ps1` performs the
complete build, source archiving and checks. `component.py validate` validates the
result. Neither weights nor Rust tools are installed globally by that script.

The upstream app-store permission only addresses distribution-platform conflicts;
it does not remove the corresponding-source obligations of the GPL. A combined
application must satisfy the GPL and all other bundled component licenses. The
host project's original MIT notices must be retained; they do not relicense TinyASR.

#!/bin/bash
# 被控组件里不靠 Windows 的那部分规矩的测试；要 Docker。
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); DOTNET=$(sed -n 's/^DOTNET=//p' "$here/../build.sh")
docker run --rm -m 2g -v "$here/..":/in:ro -e DOTNET_CLI_TELEMETRY_OPTOUT=1 -e DOTNET_NOLOGO=1 "$DOTNET" bash -euc '
  mkdir /t; cd /t; cp /in/restart_pass.cs /in/key_chord.cs /in/screen_size.cs /in/tests/*_test.cs .
  echo "<Project Sdk=\"Microsoft.NET.Sdk\"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net8.0</TargetFramework><RollForward>Major</RollForward><Nullable>enable</Nullable><ImplicitUsings>enable</ImplicitUsings></PropertyGroup></Project>" > t.csproj
  dotnet run' </dev/null

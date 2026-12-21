#!/usr/bin/env bash
# Linux x86_64 のクリーンなチェックアウトで実行する。
set -euo pipefail

tools=$(mktemp -d)
trap 'rm -f -- "$tools"/{deny.tgz,leaks.tgz,cargo-deny,gitleaks}; rmdir -- "$tools"' EXIT

# 版と配布元のリリースの SHA-256 を一緒に更新する。
curl --proto '=https' --proto-redir '=https' -fsSL --retry 2 \
  https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz \
  -o "$tools/leaks.tgz"
echo "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb  $tools/leaks.tgz" | sha256sum --check
tar -xzOf "$tools/leaks.tgz" gitleaks > "$tools/gitleaks"
chmod 700 "$tools/gitleaks"
"$tools/gitleaks" dir . --redact --no-banner

curl --proto '=https' --proto-redir '=https' -fsSL --retry 2 \
  https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.3/cargo-deny-0.22.3-x86_64-unknown-linux-musl.tar.gz \
  -o "$tools/deny.tgz"
echo "f035cdae94653ba549241b4ef9e442b35649e9f7f5c1ee462381571763a9ff8c  $tools/deny.tgz" | sha256sum --check
tar -xzOf "$tools/deny.tgz" cargo-deny-0.22.3-x86_64-unknown-linux-musl/cargo-deny > "$tools/cargo-deny"
chmod 700 "$tools/cargo-deny"
for manifest in server/Cargo.toml crates/*/Cargo.toml; do
  "$tools/cargo-deny" --config .github/deny.toml --locked --manifest-path "$manifest" \
    check advisories licenses sources
done
npm --prefix web run check:dependencies

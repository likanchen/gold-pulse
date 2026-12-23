# 安全说明

## 更新包校验

GoldPulse 仅从 `likanchen/gold-pulse` 的 GitHub Release 下载更新包，并依次校验：

1. HTTPS 且主机属于 GitHub 的受信任域名；
2. 更新包 SHA-256（GitHub asset digest 或 `SHA256SUMS.txt`）；
3. 更新包 RSA-3072 签名（`GoldPulse-portable-vX.Y.Z.zip.sig`，公钥内置于程序）；
4. ZIP 结构、文件类型、体积上限与路径穿越防护。

更新不会读取或保存用户 GitHub 令牌。私钥不入库、不随程序分发。

## 报告漏洞

请优先通过 GitHub 仓库的 **Security → Report a vulnerability**（私密漏洞报告）提交，
不要公开披露未修复的利用细节。请附复现步骤、影响版本与可能的修复建议。

## 支持的版本

仅最新 Release 接受安全修复；旧版本请先更新。

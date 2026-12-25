# 安全说明

## 更新包校验

GoldPulse 仅从 `likanchen/gold-pulse` 的 GitHub Release 下载更新包，并依次校验：

1. HTTPS 且主机属于 GitHub 的受信任域名；
2. 更新包 SHA-256（GitHub asset digest 或 `SHA256SUMS.txt`）；
3. 更新包 RSA-3072 签名（`GoldPulse-portable-vX.Y.Z.zip.sig`，公钥内置于程序）；
4. ZIP 结构、文件类型、体积上限与路径穿越防护。

更新不会读取或保存用户 GitHub 令牌。私钥不入库、不随程序分发。

## 休市日历更新

在线更新日历时会同时下载 `holidays.json.sig`，并用程序内置的同一把 RSA-3072 发布公钥验签（签名覆盖 UTF-8、LF 规范化后的日历文本）。验签失败即拒绝写入，因此日历可以独立于程序版本更新而不依赖“与内置文件逐字节相同”。测试会校验随仓库日历与签名匹配。

## 凭据与诊断

设置导出默认移除代理 URL 中的用户名/密码；导入前需要确认变更预览并自动备份原设置；诊断包导出会替换用户目录、配置目录、安装路径并隐藏代理凭据。运行日志仍建议在分享前人工复核。

## Windows 代码签名状态

OTA 更新使用程序内置公钥验签；Windows Authenticode 代码签名（减少 SmartScreen “未知发布者”提示）需要独立证书，当前 Release 尚未启用。启用后仍会保留上述 OTA 验签与 SHA-256 校验。

## 报告漏洞

请优先通过 GitHub 仓库的 **Security → Report a vulnerability**（私密漏洞报告）提交，
不要公开披露未修复的利用细节。请附复现步骤、影响版本与可能的修复建议。

## 支持的版本

仅最新 Release 接受安全修复；旧版本请先更新。

# 安全说明

## 更新包校验

GoldPulse 仅从 `likanchen/gold-pulse` 的 GitHub Release 下载更新包，并依次校验：

1. HTTPS 且主机属于 GitHub 的受信任域名；
2. 更新包 SHA-256（GitHub asset digest 或 `SHA256SUMS.txt`）；
3. 更新包 RSA-3072 签名（`GoldPulse-portable-vX.Y.Z.zip.sig`，公钥内置于程序）；
4. ZIP 结构、文件类型、体积上限与路径穿越防护。

更新不会读取或保存用户 GitHub 令牌。私钥不入库、不随程序分发。

## 休市日历更新

在线更新日历时会同时下载 `holidays.json.sig`，并用程序内置的同一把 RSA-3072 发布公钥验签（签名覆盖 UTF-8、LF 规范化后的日历文本）。验签失败即拒绝写入，因此日历可以独立于程序版本更新而不依赖“与内置文件逐字节相同”。程序默认在启动后和每 24 小时自动检查已签名日历，使用 ETag 条件请求；只有远端更新日期/覆盖截止日期比当前更新且验签通过时才自动应用，失败只记录日志并按 30 分钟起退避。测试会校验随仓库日历与签名匹配、拒绝篡改签名与无效日历。

全球市场日历（SGE/LBMA/COMEX/OSE/MCX/DGCX/HKGX 的 `market_calendars/*.json`）每个文件都有独立 `.sig`，使用同一把 RSA-3072 发布公钥验签并按市场分别使用 ETag；只有远端 `updated_at` 更晚、验签和 schema 校验均通过时才写入 `%APPDATA%\GoldPulse\market_calendars\`。无效覆盖会回退随包内置文件。自动更新同样仍需维护者在年度公告或临时变更后更新并签名，不等于免维护。

自 v1.15 起，应用与上金所日历的远端更新地址改为独立 `calendar-data` 分支；每周 GitHub Actions 的 `calendar-data.yml` 运行发布器生成可自动核对的年度数据，通过仓库 Secret `UPDATE_SIGNING_KEY` 签名并推送到该分支。应用仍然只信任内置 RSA 公钥验证通过的签名数据。COMEX/HKGX 的来源需要人工核对时，工作流会自动创建 Issue；自动签名意味着仓库 Actions 与 Secret 的安全性尤为重要。

## 凭据与诊断

设置导出默认移除代理 URL 中的用户名/密码；导入前需要确认变更预览并自动备份原设置；诊断包导出会替换用户目录、配置目录、安装路径并隐藏代理凭据。运行日志仍建议在分享前人工复核。

## Windows 代码签名状态

OTA 更新使用程序内置公钥验签；Windows Authenticode 代码签名（减少 SmartScreen “未知发布者”提示）需要独立证书，当前 Release 尚未启用。启用后仍会保留上述 OTA 验签与 SHA-256 校验。

## 报告漏洞

请优先通过 GitHub 仓库的 **Security → Report a vulnerability**（私密漏洞报告）提交，
不要公开披露未修复的利用细节。请附复现步骤、影响版本与可能的修复建议。

## 支持的版本

仅最新 Release 接受安全修复；旧版本请先更新。

# huawei-cloud-grow-daily

华为云开发者「成长中心」（`grow.developer.huaweicloud.com`）无人值守每日积分自动化部署。

## 首次登录（需人工扫码一次）

```powershell
cd C:\Users\Lee\.gemini\antigravity\scratch\huawei-cloud-grow-daily
python bin\login_ctl.py --account 1 --interactive
```

浏览器将以直连模式打开两个标签页（成长中心 + GitCode）：
1. 在成长中心使用华为云 App 扫码登录（如遇「请选择参与账号」弹窗，请手动选定）。
2. 在 GitCode 使用华为账号登录，并确认已在 `https://hands-on-agent.developer.huaweicloud.com/#tasks` 绑定 GitCode 用户名。
3. 回到终端按回车，脚本会自动 pin Cookie、走 CDP `Browser.close` 优雅关闭并校验 SQLite 落盘。

## 常用验收与运维命令

```powershell
# 只读自检（登录态 + Cookie 落盘 + 无残留浏览器）
pwsh -NoProfile -ExecutionPolicy Bypass -File bin\daily.ps1 -Check

# 推送链路自测（PushPlus）
pwsh -NoProfile -ExecutionPolicy Bypass -File bin\daily.ps1 -AlertTest

# 手工跑一轮完整任务
pwsh -NoProfile -ExecutionPolicy Bypass -File bin\daily.ps1 -Mode main

# 查看浏览器状态 / 安全关闭
python bin\browserctl.py status --account 1
python bin\browserctl.py stop --account 1

# 查看计划任务状态
Get-ScheduledTaskInfo -TaskName HuaweiGrow-Main,HuaweiGrow-Retry,HuaweiGrow-Watchdog | Format-Table TaskName,NextRunTime,LastRunTime,LastTaskResult
```

## 可选：开启密码自愈

如需登录过期时自动密码重登（每日每号限 1 次，连续 3 次密码错自动暂停，跳过 MFA 绑定引导页、遇真验证码即停）：
在 `state\account-password` 中放两行（第 1 行账号，第 2 行密码），确保 `state\` 下只有一个 `*-password` 文件。

## 扩展多账号

在 `config.json` 中将 `"accounts": ["1"]` 改为 `["1", "2"]`，然后为账号 2 执行 `python bin\login_ctl.py --account 2 --interactive`。账号 2 自动隔离使用 `browser-profile2/`、`state2/`、`logs/acct2/` 和 CDP 端口 `9223`，与账号 1 串行执行并随机错峰 60–180 秒。

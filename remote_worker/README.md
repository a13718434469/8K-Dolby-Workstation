# 使用自己的远端工作站

客户端连接您已配对的 OpenSSH 主机，每台电脑分别保存自己的选择。视频和可选的独立音轨经 SFTP 传到这台主机。远端直接使用投稿助手的 `make_job`、`Pipeline` 和导出质检，生成 MP4 和对应的质量报告。

## 首次部署

1. 在自有 Windows 工作机上启用 OpenSSH Server，允许该用户使用 SFTP。确认从客户端用该 SSH 别名登录时的主机指纹，配置非交互认证。客户端和工作机均需要留出存放素材及成片的空间。
2. 将完整 Windows 便携包解压到远端 SSH 用户主目录下的 `BiliDolby/app`。应有 `BiliDolby/app/runtime/python.exe`、`BiliDolby/app/app/cli.py` 和 `BiliDolby/app/app/remote_worker/worker.py`。若原有便携包未包括本目录，请把与客户端相同版本的 `remote_worker` 复制到便携包的 `app` 子目录。显卡驱动、Vulkan 与适用的硬件编码器应安装在工作机上。素材放在任务目录即可。
3. 在客户端项目目录运行 `python -X utf8 -m remote_worker.client configure 我的SSH别名`，将示例替换为实际的英数字别名。若客户端也使用便携包，在便携包根目录用 `.\runtime\python.exe -X utf8 -m remote_worker.client configure 我的SSH别名`。命令在检查远端关键工具后保存此用户的选择。自定义安装目录可用 `--root BiliDolby/app`，填相对 SSH 用户主目录的路径，子目录限英文字母、数字、点、下划线和横线。

Windows 的配置文件位于 `%LOCALAPPDATA%/BiliVideoStudio/remote/active-profile.json`，只记录主机别名、安装类型和相对目录。运行 `python -m remote_worker.client clear` 即取消配对。对于已具备完整原生 Linux 依赖的源码工作站，选择 `--layout linux-source`，安装目录需包含 `.venv/bin/python`、`cli.py`、同版本的 `remote_worker/` 及原生工具。Windows 便携包包含 Windows 版工具。

## 提交与取回

```powershell
python -X utf8 -m remote_worker.client submit "D:/视频/原片.mp4"
python -X utf8 -m remote_worker.client jobs
python -X utf8 -m remote_worker.client status <任务编号>
python -X utf8 -m remote_worker.client fetch <任务编号> "D:/视频/成片.mp4"
```

`submit` 可加 `--audio "D:/音乐/音轨.mka"`。上传完成后远端在后台运行，多个作业排队共用同一台工作机。关闭客户端后可凭任务编号取回 MP4 和 `.quality.json`。客户端以 SHA-256 核验传输，遇到同名的不同内容会保护已有文件。工作机重启后，可用 `restart <任务编号>` 从已有工作站断点继续。用 `cancel <任务编号>` 可停止正在运行或正在排队的任务。远端的原片、成片、日志均保存在安装根的 `jobs/<任务编号>/`，取回后可从工作机清理对应作业目录。

## 桌面集成

`active_profile()` 返回已配对的配置，未配置时返回 `None`。在后台线程调用 `submit(profile, video, audio=None, on_update=None, cancel_event=None)`，得到任务编号。`status(profile, job_id)` 提供 `state`、`detail` 与 0–100 的 `progress`；建议每隔 15–30 秒查询一次。终态为 `succeeded`、`failed` 或 `cancelled`。成功后调用 `fetch(profile, job_id, output, on_update=None, cancel_event=None)`。提交与取回中的回调接收状态字典，`cancel_event` 接受 `threading.Event`。已启动的远端导出使用 `cancel(profile, job_id)`。关闭后重新打开时可从 `remembered_jobs()` 读取历史任务及其配对主机。`check(profile)` 检查连接、核心工具及剩余空间，具体编码能力以该机器的实际导出和质检为准。

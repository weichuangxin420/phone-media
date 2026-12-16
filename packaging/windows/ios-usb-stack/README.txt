Phone Media Windows iPhone USB 替代驱动栈（实验）
==================================================

这个目录是 Windows 安装包的附加实验组件，用于 Apple Mobile Device / Apple Devices 无法正常提供 iPhone USB 通道的机器。它不属于应用自动安装的常规功能，也不会在后台自动运行安装。

组成
----
- wdi-simple.exe：libwdi 提供的通用驱动安装器（LGPLv3，见附带的许可证文本）。
- usbmuxd.exe：chotgpt/quicktime_video_hack_windows 仓库的 tool/usbmuxd.exe（MIT，2024-02-02 构建），固定监听 127.0.0.1:37015。
- install-ios-usb-stack.ps1：安装/配置脚本（需要管理员）。
- uninstall-ios-usb-stack.ps1：停止并移除服务、尝试恢复 Apple USB 驱动绑定（需要管理员，最好在 iPhone 已连接时运行）。
- install-ios-usb-stack.cmd / uninstall-ios-usb-stack.cmd：手动双击入口。
- binaries.json 位于源码仓库 packaging/windows/ios-usb-stack/，不随最终用户包分发。

它会做什么
----------
1. 确认当前有且只有一台 iPhone 的苹果复合 USB 设备（仅支持 VID_05AC / PID_12A8；不支持 iPad、恢复模式或其他 PID）。没有检测到手机或多台 iPhone 时在创建 ProgramData 目录之前退出（2），27015 端口冲突也在创建目录前退出（3）；这些早退不修改驱动、任务、端口转发、ACL 或日志目录。
2. 通过工具哈希与设备检查后，才创建/收紧 C:\ProgramData\Phone Media\ios-usb-stack，记录当前 iPhone 设备信息到 C:\ProgramData\Phone Media\ios-usb-stack\state\before-stack.txt；在停止 Apple 进程或改绑驱动前写入 installed.json（complete=false），之后的失败也可由卸载器清理。只有 idevice_id 实际读到 UDID 后才更新为 complete=true；中途失败不会自动回滚已停用进程、驱动、任务或部分端口转发。
3. 停止 AppleDevices.exe、AppleMobileDeviceLauncher.exe、AppleMobileDeviceProcess.exe（如存在），释放 127.0.0.1:27015。
4. 若设备未绑定 libusb0，则用 wdi-simple.exe 把 iPhone 的 USB 复合设备绑定到 libusb-win32；这一步会替换当前苹果 USB 驱动。
5. 把 usbmuxd.exe 复制到 C:\ProgramData\Phone Media\ios-usb-stack\（该目录先限制为仅 Administrators/SYSTEM 可写，拒绝 reparse point 和非管理员所有者），注册 SYSTEM 计划任务 PMD_Usbmuxd_Qvh（AtStartup 触发、失败自动重试）并启动，监听 37015。
6. 仅在 127.0.0.1:27015 空闲或已是一条 127.0.0.1:27015 -> 127.0.0.1:37015 的 portproxy 规则时，重建该精确映射并确认 37015 的监听进程就是刚部署的 usbmuxd.exe。其他 27015 监听者或规则会以端口冲突退出（3），不会删除无关规则。
7. 用安装目录里的 resources\bin\idevice_id.exe -l 验证能看到 iPhone UDID（最多轮询 40 次 × 500ms，即 20 秒）；成功后才把 installed.json 标记 complete=true。

使用条件与风险
--------------
- 需要管理员权限（UAC），且必须把 iPhone 接到电脑并解锁。
- 需要手机上已经信任过此电脑的配对记录；如没有，先用 Apple Devices 完成信任一次，再使用本组件。
- 会替换 iPhone 的 USB 驱动绑定并停用 Apple Devices 的 USB 服务；在用这个栈期间，Apple Devices、iTunes、备份同步等苹果原生 USB 功能可能不可用。
- 本组件不会，也不能自动修复 PDD_ACCESS / AppleKmdfFilter 相关问题；安装前请确认这样做符合你所在组织的安全策略。
- 第三方程序未由 Phone Media 审计；usbmuxd 会以 SYSTEM 计划任务运行。仅在了解风险时使用。
- 交互安装勾选本组件时，安装器才调用管理员脚本（脚本会请求 UAC）；静默安装附加 /EnableIosUsbStack 时必须在已提升的管理员上下文中运行，不会弹 UAC（权限不足脚本返回 12）。不勾选/不传参的普通升级不会改动本组件。
- 若曾通过本组件安装成功，卸载后重新启动 Apple 设备（或重启电脑）以恢复苹果 USB 通道；安装/卸载进行时会停用 Apple Devices 用户态进程，不会自动重新启动它们。

安装器中的入口
--------------
- 交互安装：附加任务页勾选「安装 iPhone USB 替代驱动栈（实验，需要管理员权限）」。
- 静默安装：Phone Media Setup <版本>.exe /S /EnableIosUsbStack
  若手机未连接（创建目录前退出 2，无残留）、脚本失败或 UAC 被取消，交互安装器仍会完成 Phone Media 本身的安装但以脚本的同一非零退出码结束；静默安装也会传播该退出码，不再固定返回 0。失败可能已停用 Apple 进程、改绑驱动或留下计划任务/部分 portproxy，脚本不做自动回滚；可重新运行安装器，或卸载 Phone Media 让卸载器清理（installed.json 在首次系统改动前写入，卸载器据此触发清理）。
- 已经安装 Phone Media 后，也可以在当前目录右键以管理员身份运行 PowerShell：
  powershell -NoProfile -ExecutionPolicy Bypass -File .\install-ios-usb-stack.ps1
  或双击 install-ios-usb-stack.cmd。

如何移除 / 恢复
--------------
- 先退出 Phone Media，把 iPhone 接上并解锁，然后在管理员 PowerShell 中运行：
  powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall-ios-usb-stack.ps1
  它会停止并删除 PMD_Usbmuxd_Qvh 任务、移除 27015 的端口转发，并通过设备重新枚举尝试恢复 Apple USB 驱动绑定。
- 也可以卸载 Phone Media：卸载器检测到 C:\ProgramData\Phone Media\ios-usb-stack\installed.json（包括失败安装留下的 complete=false 记录）时会调用上述清理；交互卸载会请求管理员权限，静默卸载（Uninstall.exe /S）传 -NoElevate、不弹 UAC，必须在管理员上下文中运行。非管理员运行静默卸载时脚本返回 12：Phone Media 的应用文件仍会被移除，但替代栈清理保留，卸载器以 12 结束。
- 卸载恢复只在能确认：按 installed.json 记录的 instanceId 重新出现，且 DEVPKEY_Device_Service 回到 usbccgp 时才算成功；记录缺失/损坏不会猜测其他 iPhone。手机不在、超时、服务为空/libusb0/其他值，或任务/进程/portproxy/目录任一清理失败或未确认，都会返回 7，并保留 remove-stack.ps1 供稍后重试（驱动恢复 pending 写 driver-restore-pending.txt，清理未完成写 cleanup-pending.txt）。
- 如果卸载时 iPhone 没连接，清理会留下 C:\ProgramData\Phone Media\ios-usb-stack\remove-stack.ps1 和 driver-restore-pending.txt；连接并解锁手机后，用管理员 PowerShell 运行该脚本即可完成驱动恢复。
- 退出组件后，重新启动 Apple Devices 即可回到苹果的 USB 通道。

日志与退出码
------------
- 日志：C:\ProgramData\Phone Media\ios-usb-stack\logs\
- 安装脚本退出码：0 成功；1 其他错误；2 没有 iPhone / 多个 iPhone；3 端口被占；4 驱动绑定失败；5 usbmuxd 或 portproxy 未监听；6 idevice_id 未返回 UDID；11/12 提权问题。
- 卸载脚本退出码：0 已确认恢复（或本来已回到 usbccgp）且全部清理完成；7 Apple 驱动恢复未确认或清理未完成（保留恢复入口）；1 其他错误；11/12 提权问题（12 也用于静默分支缺少管理员权限）。

工具来源与许可
--------------
- wdi-simple.exe：Timocop/libwdi-wdi-releases v1.0 x64.zip，SHA-256 27b6d9847d874674b7c412af124acf64b0b1efa397e3bbea8eab9950a6a08ee0。libwdi 采用 LGPLv3；附 libwdi-COPYING.txt、libwdi-COPYING.LESSER.txt。
- usbmuxd.exe：https://github.com/chotgpt/quicktime_video_hack_windows 的 tool/usbmuxd.exe（HEAD 9e67447），SHA-256 9d8253830bebddafd0444e1e8a04a9a35615a9666070ed20619aa379d1c60707；MIT 许可，附 usbmuxd-LICENSE.txt。


import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { app } from "electron";
import { driverResult } from "../shared/iphone-driver";

const powershell = path.join(process.env.SystemRoot ?? "C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
const args = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"];
let checking: Promise<string> | undefined;

export function checkIphoneDriver(): Promise<string> {
    if (process.platform !== "win32" || !app.isPackaged) return Promise.resolve(driverResult("unsupported"));
    const script = path.join(process.resourcesPath, "app", "native", "ios-usb-stack", "check-driver.ps1");
    checking ??= new Promise<string>((resolve) => {
        execFile(powershell, [...args, script], { windowsHide: true, timeout: 15000, maxBuffer: 4096 }, (err, output) => {
            resolve(driverResult(err ? "failed" : output.trim()));
        });
    }).finally(() => { checking = undefined; });
    return checking;
}

// 在不勾选登录启动时，仍允许打开应用时按需启动已启用的组件。
export function startInstalledMux(): void {
    if (process.platform !== "win32" || !app.isPackaged || !process.env.ProgramFiles) return;
    const root = path.join(process.env.ProgramFiles, "Phone Media USB");
    if (!existsSync(path.join(root, "enabled"))) return;
    execFile(powershell, [...args, path.join(root, "start-netmuxd.ps1")],
        { windowsHide: true, timeout: 15000, maxBuffer: 4096 }, () => {});
}

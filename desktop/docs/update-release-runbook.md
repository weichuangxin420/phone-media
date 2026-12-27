# Phone Media 桌面端更新服务 —— 发布与运维 Runbook

版本：2.0（2026-12-17）
接口契约：同目录 update-api.md
服务实现：desktop/update-service/
当前部署：http://hanshousang-hss.test.net/update/desktop/latest

> 说明：历史发布记录中的旧构建机挂载路径仅作历史证据；当前构建机路径为 `/Applications/dev/iphone-media-desktop`，执行命令时不要照抄旧路径。

## 1. 架构与边界

- 更新接口与「文案后端」共用同一个 origin，不新增 UPDATE_ORIGIN，不改客户端设置页。
- 目前是内网 HTTP 测试阶段：SHA-256 只证明完整性，不证明来源；安装包未签名。不要对外宣称已具备安全更新能力。
- 数据目录与前端静态目录分离：

      /Users/anduyin/charles_goods_data/app/update-service-data/
        manifests/          正式清单（platform-arch-stable.json）
        assets/             不可变安装包（platform/arch/version/文件）
        audit/publish-log.jsonl
        locks/              发布互斥锁
        withdrawn/          撤下清单归档
        maintenance.flag    存在时接口返回 503

- 更新接口由 frontend-server.mjs 先于静态 fallback 拦截；/phone-media/ 由同一服务直接返回文件，不经过 sirv。

## 2. 部署服务

本机（构建机）路径：/Applications/dev/iphone-media-desktop/desktop/update-service

1）上传代码（不要用 --delete）：

    rsync -az --exclude node_modules \
      /Applications/dev/iphone-media-desktop/desktop/update-service/ \
      anduyin@proxy.test.net:/Users/anduyin/charles_goods_data/app/frontend/update-service/

SSH 端口 32128，当前用默认 key；命令：

    ssh -p 32128 -o BatchMode=yes anduyin@proxy.test.net

2）确认 frontend-server.mjs 已包含集成代码（首次部署时打补丁，之后升级服务代码不需要重打）：

    import { createUpdateService, UPDATE_PATH } from './update-service/update-service.mjs';

    const UPDATE_DATA_DIRECTORY = process.env.UPDATE_SERVICE_DATA_DIR
      || resolve(ROOT_DIRECTORY, '..', 'update-service-data');
    const UPDATE_PUBLIC_ORIGIN = process.env.UPDATE_PUBLIC_ORIGIN
      || 'http://hanshousang-hss.test.net';
    const updateService = createUpdateService({
      rootDir: UPDATE_DATA_DIRECTORY,
      publicOrigin: UPDATE_PUBLIC_ORIGIN
    });

并在 request 回调中、statically 处理之前：

    if (requestPath === UPDATE_PATH || requestPath.startsWith('/phone-media/')) {
      void updateService.handle(request, response);
      return;
    }

2026-11-16 该文件曾被其他项目覆盖，update 路由整段丢失（线上接口 404）；按本节重新打补丁即可恢复，打补丁前先备份（如 `frontend-server.mjs.bak-update-restore-20261116-201544`）。当前实现是先取 `const requestPath = ...` 再比较。

3）重启前端。supervisor 每 30 秒检查 3000 端口，kill 后会拉起；也可以直接执行：

    kill <frontend-pid>
    /Users/anduyin/charles_goods_data/runtime/node/node \
      /Users/anduyin/charles_goods_data/app/frontend/frontend-server.mjs

4）语法检查（服务器 PATH 没有 node）：

    /Users/anduyin/charles_goods_data/runtime/node/node --check \
      /Users/anduyin/charles_goods_data/app/frontend/update-service/update-service.mjs
    /Users/anduyin/charles_goods_data/runtime/node/node --check \
      /Users/anduyin/charles_goods_data/app/frontend/update-service/publish.mjs

## 3. 发布前构建

> 2026-12-13 状态：源码/Windows 本机安装版为 **0.1.45**；线上 Windows/x64 与 macOS/arm64 均已发布 **0.1.45**（`publishedAt` `2026-12-13T14:10:36Z` / `14:10:37Z`）。0.1.45 承接 0.1.44 的 Windows Android 设备发现修复（过滤串口 COM1 / 非 Apple MTP WPD、27015 未监听时 0 ms 跳过 `idevice_id` 5 秒阻塞）与 Windows 原生 NSIS 打包脚本，并修复 Windows 下企业安全策略拦截 `adb push`（`WinError 590`）时无法投屏的问题：同包 `adb version` 正常时跳过无效的 `adb kill-server` 重启并自动回退到零文件推送的只读 `screenrecord` 兼容通道与 ADB 控制。Windows 0.1.45 已在 Windows 11 + 真实 Xiaomi 14 完成原生构建、`/S` 静默升级、`--self-check` 10/10 与三档投屏/控制/录屏真机验收；macOS 本机安装版仍为 0.1.43（0.1.45 DMG 已验证签名与 `hdiutil verify`）。

版本号只改 desktop/package.json 和 package-lock.json；客户端源码不动：

    cd /Applications/dev/iphone-media-desktop/desktop
    npm version 0.1.39 --no-git-tag-version   # 当前源码版本；发布时由 Lead 统一改为最终版本
    npm run build

### macOS

    bash scripts/package_macos_app.sh --no-build
    bash scripts/package_macos_dmg.sh

产物：

    build/Phone-Media-<version>-arm64.dmg
    build/Phone-Media-<version>-arm64.dmg.sha256

0.1.1 历史实测：130,774,941 bytes，sha256 e3dd082001beffcbf965890d9b0f071eb7dab52a3320fb51c357f1eded9d6d49。

### Windows（本期重点）

WPD 后备通道需要真实的 Windows helper，不能在 macOS 伪造。已有 helper：

    desktop/artifacts/windows-desktop-20261103/wpd-helper/bin/wpd/
      wpd-helper.exe
      wpd-bridge.exe

构建：

    bash scripts/package_windows_app.sh --no-build \
      --wpd-helper-dir /Applications/dev/iphone-media-desktop/desktop/artifacts/windows-desktop-20261103/wpd-helper/bin/wpd

产物：

    desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup <version>.exe

如果没有可用 helper，必须在 Windows 上运行 scripts/build_windows_wpd_helper.ps1，再把生成的 bin/wpd 通过 --wpd-helper-dir 传入；不要用空文件或 0.1.0 安装包冒充新版本。

## 4. 发布 CLI

在服务器上执行。务必显式传 --root：publish.mjs 的默认数据目录是 update-service/store，和运行时读取的 app/update-service-data 不是同一个；不传会把清单发到错误目录，线上仍然 404。

    NODE=/Users/anduyin/charles_goods_data/runtime/node/node
    PUB=/Users/anduyin/charles_goods_data/app/frontend/update-service/publish.mjs
    ROOT=/Users/anduyin/charles_goods_data/app/update-service-data

### 发布

    $NODE $PUB publish --root "$ROOT" \
      --platform windows --arch x64 --version 0.1.1 \
      --file /path/Phone-Media-0.1.1-x64.exe \
      --notes "新增 Windows 更新支持。" \
      --operator hanshousang

    $NODE $PUB publish --root "$ROOT" \
      --platform macos --arch arm64 --version 0.1.1 \
      --file /path/Phone-Media-0.1.1-arm64.dmg \
      --notes "修复设备切换后的媒体列表刷新问题。" \
      --operator hanshousang

说明：
- kind 由扩展名推断（.exe→exe，.dmg→dmg），也可以显式 --kind。
- 发布顺序建议：先 Windows，再 macOS；两个平台各自独立，互不顶替。
- 同一版本、同一文件重复发布是幂等复用；低版本拒绝；同一路径内容不同拒绝。
- 发布成功后清单原子替换，旧清单在替换前始终可用。

### 查看与校验

    $NODE $PUB list --root "$ROOT"
    $NODE $PUB list --root "$ROOT" --json
    $NODE $PUB verify --root "$ROOT"

### 撤下

    $NODE $PUB withdraw --root "$ROOT" --platform windows --arch x64 --operator hanshousang

撤下后该 platform/arch 返回 404，不会回退到旧版本冒充最新。重新发布更高版本即可恢复。

### 维护窗口

    $NODE $PUB maintenance on --root "$ROOT"
    $NODE $PUB maintenance off --root "$ROOT"

维护期间接口返回 503 + Retry-After: 120；静态页面和下载不受影响。

## 5. 发布后验收（每次必做）

    BASE=http://hanshousang-hss.test.net
    curl --noproxy '*' -sS -D - "$BASE/update/desktop/latest?platform=windows&arch=x64&currentVersion=0.1.0&channel=stable"

检查：
- 200，Content-Type: application/json; charset=utf-8，Cache-Control: no-store
- schema=1，channel=stable，latestVersion=0.1.1
- asset.platform=windows、asset.arch=x64、asset.kind=exe/msi
- asset.size 与真实文件 stat 一致，asset.sha256 与 shasum/Get-FileHash 一致
- asset.url 可直接 GET，无登录、无 HTML 跳转、Content-Length 精确

无更新：

    currentVersion=0.1.1 → 200 且 asset=null

未发布平台：

    platform=macos&arch=x64 → 404（不能 200 + asset:null）

错误路径：

    platform=linux → 400
    POST → 405，Allow: GET

真实下载：

    curl --noproxy '*' -L -o /tmp/Phone-Media.exe "<asset.url>"
    shasum -a 256 /tmp/Phone-Media.exe
    stat -f%z /tmp/Phone-Media.exe

## 6. 原子性与故障演练

发布流程的不可破坏约束：
1. 先写临时文件并复核源/临时文件 SHA-256 与大小；
2. rename 到版本化不可变路径；
3. 再次复核目标文件；
4. 最后才原子 rename 清单。

演练方式（在测试数据目录）：
- 把 --file 指向不存在的文件：清单不变，旧版本仍返回。
- 发布中途 kill 进程：最多留下 assets 下的临时/未引用文件，清单不变；用 verify 检查，并人工清理未被清单引用的 upload-* 残留文件。
- 手工把目标 asset 改坏：接口返回 500，不会把坏包当最新版。
- 两个发布进程并发：第二个因 locks/<platform>-<arch>-stable.lock 直接失败。

注意：不要用 rsync --delete 清理数据目录；不要手工编辑 manifests 下的 JSON。

## 7. 发布流程示例（0.1.2，已于 2026-11-10 执行）

1）在客户端仓库把 desktop/package.json 升到 0.1.2（npm version 0.1.2 --no-git-tag-version），重新 build。
2）构建 Windows：

    bash scripts/package_windows_app.sh --no-build \
      --wpd-helper-dir .../wpd-helper/bin/wpd

3）构建 macOS：

    bash scripts/package_macos_app.sh --no-build
    bash scripts/package_macos_dmg.sh

4）记录两个产物的真实大小与 SHA-256：

    stat -f%z "Phone Media Setup 0.1.2.exe"
    shasum -a 256 "Phone Media Setup 0.1.2.exe"
    shasum -a 256 build/Phone-Media-0.1.2-arm64.dmg

5）上传安装包到服务器临时目录（不要直接放进 assets；由 publish 负责不可变落盘）：

    scp -P 32128 "Phone Media Setup 0.1.2.exe" \
      anduyin@proxy.test.net:/Users/anduyin/charles_goods_data/tmp/
    scp -P 32128 build/Phone-Media-0.1.2-arm64.dmg \
      anduyin@proxy.test.net:/Users/anduyin/charles_goods_data/tmp/

6）执行 publish（Windows 优先），然后 verify 与第 5 节验收。
7）在 Windows 11 x64（或 Arm64 上的 x64 模拟）真实安装 0.1.2，启动后在设置页确认版本；macOS 同样确认。
8）若 0.1.2 有问题：不要复用旧 URL。发布 0.1.3 修复包，或 withdraw 对应 platform/arch。
9）发布完成后清理临时目录中的安装包；assets 下的版本化文件保留，供已发布版本继续下载。

### 0.1.6（2026-11-10 已执行）

- 产物：macOS `Phone-Media-0.1.6-arm64.dmg`，129,574,119 B，sha256 `37e4d6d483d65997e7e14819960670202f6943fa048e8f652a3e04de904e70cb`；Windows `Phone Media Setup 0.1.6.exe`，209,177,794 B，sha256 `4d3a79f4e63ceca5cf79f8f4541922cddc9e290fea22f447af44f92bbe89fa3e`。
- 发布：`publishedAt` 为 `2026-11-10T07:30:06Z`（windows/x64）与 `2026-11-10T07:30:12Z`（macos/arm64），release notes 为「修复 Windows 自动覆盖安装：下载后静默覆盖并自动重启；新增媒体刷新间隔自动档；补充启动、刷新、连接耗时日志。」。
- 验收：两平台 `currentVersion=0.1.5` 均返回 0.1.6 且 asset size/sha256 正确，`currentVersion=0.1.6` 返回 `asset=null`；两个 asset 直链下载的 size/sha256 与清单一致；安装版 0.1.6 设置页检查显示「已是最新版本 v0.1.6。」。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；Windows 客户端未在发布后重跑线上检查；0.1.3–0.1.5 未单独发布。

### 0.1.7（2026-11-10 已执行）

- 产物：macOS `Phone-Media-0.1.7-arm64.dmg`，**129,574,376 B**，sha256 `9e354a32c97c94dd7dde248bc872ae5f6f9db8ee2010ed636465f32710dfbd7d`；Windows `Phone Media Setup 0.1.7.exe`，**209,035,667 B**，sha256 `e59afbe1a808156dbeabd8091b13410a550673765339c7c2e44ff04d2e8ec233`。
- 发布：`publishedAt` 为 `2026-11-10T08:33:45Z`（windows/x64）与 `2026-11-10T08:33:46Z`（macos/arm64），release notes 为「修复 Windows 端 iPhone（WPD）媒体列表加载慢与超时：无变更指纹的通道复用缓存，不再每轮触发整库扫描。」；`publish list` / `verify` 通过。
- 验收：两平台 `currentVersion=0.1.6` 均返回 0.1.7 且 asset size/sha256 正确，`currentVersion=0.1.7` 返回 `asset=null`；两个 asset 直链下载的 size/sha256 与清单一致；0.1.6 安装版检查更新显示「发现新版本 v0.1.7（当前 v0.1.6），发布于 2026/11/10。」，安装版 0.1.7 显示「已是最新版本 v0.1.7。」。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；Windows 客户端未在发布后重跑线上检查（VM 访问不到内网域名）；未在 0.1.6 上实际点击「下载并安装」，覆盖安装链路由此前 0.1.5→0.1.6 E2E 覆盖。

### 0.1.8（2026-11-10 已执行）

- 产物：macOS `Phone-Media-0.1.8-arm64.dmg`，**129,584,961 B**，sha256 `1d6f81d295e82495c22812a5c099cbe3dac536311becc5fb4dc7005ffc53cf31`；Windows `Phone Media Setup 0.1.8.exe`，**209,120,746 B**，sha256 `77af144a621270d4c9c0aa40c6b6845706ca6c214b19f3336fb93d2a96d0139c`（NSIS 0.1.8.0）。
- 发布：服务器 SSH 主机 IP 变为 `10.89.36.28:32128`（首次连接需 `-o StrictHostKeyChecking=accept-new`），`publish.mjs` 必须显式 `--root`；顺序 Windows→macOS，`--operator hanshousang`，release notes 为「修复 Windows 端 iPhone（WPD）首次启动媒体列表要等数分钟：新增本地列表缓存首屏，启动先展示上次结果，再在后台核对最新媒体。」；两平台 `publishedAt` 均为 `2026-11-10T09:34:13Z`，asset URL 为 `…/windows/x64/0.1.8/Phone-Media-0.1.8-x64.exe` 与 `…/macos/arm64/0.1.8/Phone-Media-0.1.8-arm64.dmg`；`publish list` 显示两条 asset=ok。
- 验收：两平台 `currentVersion=0.1.7` 均 200、latestVersion 0.1.8 且 asset size/sha256 正确，`currentVersion=0.1.8` 均 200 且 `asset=null`；两个 asset 直链重新下载后 size/sha256 与清单一致；0.1.7 安装版检查更新显示「发现新版本 v0.1.8（当前 v0.1.7），发布于 2026/11/10。」与完整更新说明，安装版 0.1.8 显示「已是最新版本 v0.1.8。」；异常 0、console error 0。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；本轮只验证「发现新版本」未点击「下载并安装」（覆盖安装链路由 0.1.5→0.1.6 E2E 覆盖）；Windows 客户端未在发布后回连线上服务（VM 访问不到内网域名）。
- 证据：`desktop/artifacts/manual-test/publish-018-20261110/`（report.md、api/、downloads/、results/、screenshots/、harness/）。

### 0.1.16（2026-11-12 已执行）

- 产物：macOS `Phone-Media-0.1.16-arm64.dmg`，**156,797,739 B**，sha256 `1f29bd8a739bcccb562f2188be76274f79ec102017363f988f9ecf7eaa6430db`；Windows `Phone Media Setup 0.1.16.exe`，**210,788,966 B**，sha256 `8f2b7f12d68afef6aa57728b7bf78c5dcea64c8f41763d749509a984bee140ab`（NSIS 0.1.16.0）。
- 发布：`publishedAt` 为 `2026-11-12T14:16:08Z`（windows/x64）与 `2026-11-12T14:16:17Z`（macos/arm64），release notes 为「新增投屏性能日志（mirror.log 会话汇总、客户端进出与渲染统计），上传诊断日志包含投屏日志；投屏页删除画质快捷入口与底部信息栏，设置入口固定在右侧栏底部。」；`publish list` / `verify` 通过。
- 验收：两平台 `currentVersion=0.1.15` 均返回 0.1.16 且 asset size/sha256 正确，`currentVersion=0.1.16` 返回 `asset=null`；错误路径 linux→400、macos/x64→404、POST→405；两个 asset 直链下载的 size/sha256 与清单一致；从该 dmg 覆盖安装的 0.1.16 在设置页检查更新显示「已是最新版本 v0.1.16。」；`codesign` 通过、`.pyc` 0。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；本轮未做 0.1.15 安装版「下载并安装」的覆盖 E2E；Windows 安装器只重建并核对包内字节一致，未在 VM 重装，也未回连线上服务。
- 证据：`desktop/artifacts/manual-test/publish-0116-20261112/`（report.md、api/、downloads/、results/、screenshots/、harness/、logs/）。

## 8. 隐私与日志

- 不收集设备 ID、设备名、手机型号、媒体文件名或用户标识。
- 更新请求的访问日志把客户端地址记为 update-client，不长期保存完整 IP/User-Agent。
- 审计日志只记录发布动作：时间、平台、架构、版本、大小、SHA-256、kind、操作者。
- 安装包 URL 不含用户名/密码；asset.url 必须是绝对 http(s) URL。

## 9. 当前已知限制

- HTTP 明文：完整性有 SHA-256，来源认证没有；生产需 HTTPS。
- Windows 安装包未签名，SmartScreen 可能提示；macOS 为 ad-hoc 签名，Gatekeeper 可能拦截。
- 客户端只做检查→下载→校验→自动覆盖安装：macOS 把 dmg 内 `.app` 复制到当前应用旁（校验 bundle id 与版本），应用退出后由脚本换包并重启；Windows 由隐藏 cmd 脚本以 `/S` 覆盖安装并重启。自动安装无法启动时回退为打开安装包手动安装。不做后台自动检查或增量更新。
- 清单未独立签名；二期可加签名清单。
- 自定义安装目录后手动移动应用（Windows）：静默升级按注册表 `HKCU\Software\Phone Media\InstallDir` 安装，装完客户端又用当前运行位置的 `process.execPath` 重启。把安装目录整体移动或复制到别处再运行，升级会装回注册表记录的目录（可能是默认目录），移动后的副本停留在旧版本、也不会被卸载；需重新安装到目标位置，或先手动清理旧目录。


## 10. 2026-11-10 0.1.2 发布记录（已执行）

- 版本：macOS / Windows 均 0.1.2，renderer 与 0.1.1 相同（`index-0KL9eR5T.js` `2428c605…`、`index-Bp2pWvsH.css` `d1e34376…`），`app.py` `255f00b7…`、`sidecar.py` `91ff0bbc…`。
- 产物：macOS `Phone-Media-0.1.2-arm64.dmg`，129,518,154 B，sha256 `e430be213974ea5a5ef55aa315d106de854868e25186cdb4a15dff7a0aca03e8`；Windows `Phone Media Setup 0.1.2.exe`，209,137,618 B，sha256 `82cff1e06c87b82a9a03e055b25d939af67fcec855d27f78c145641c8004762f`。
- 发布：Windows 优先，`--operator hanshousang`；`publishedAt` 为 `2026-11-10T02:50:23Z`（windows/x64）与 `2026-11-10T02:50:43Z`（macos/arm64）。release notes：「新增应用图标与顶栏品牌图标；补充启动、刷新、连接耗时日志。」
- 验收：两个平台 `currentVersion=0.1.1` 返回 200 + 0.1.2 + 正确 size/sha256；`currentVersion=0.1.2` 返回 200 且 `asset=null`；两个 asset 直链下载的大小与 sha256 与清单一致。macOS 安装版 0.1.1 在设置页真实检查到 v0.1.2 并显示更新说明，安装 0.1.2 后显示「已是最新版本 v0.1.2。」；Windows 安装器在 Windows 11 Arm64 VM 内 `INSTALL_EXIT=0`、`INSTALLED=yes`，启动后设置页显示「当前版本 v0.1.2」。
- 限制：两平台仍未签名，更新通道仍是明文 HTTP；Windows 未重跑真实设备 `--self-check`，也未验证 Windows 客户端下载/安装链路。
- 证据：`desktop/artifacts/manual-test/update-push-20261110/report.md` 与同目录 `screenshots/`、`results/`。


## 11. 2026-11-10 0.1.9（CR 修复，已发布）

- 内容：修复 0.1.8 WPD 冷启动磁盘缓存的「设备切换 × 读盘」竞态（`sidecar._bootstrap_media_cache()` 增加 epoch / active key 复核 + 3 项回归用例）。
- 产物：macOS `desktop/build/Phone-Media-0.1.9-arm64.dmg` 129,585,225 B sha256 `a499229db1d04c75e3bbe3794224ac8093f296d27dd7042126c6e2e58e83b4cd`；Windows `Phone Media Setup 0.1.9.exe` 209,067,386 B sha256 `ea24d9a08fc714d84b70fa5f1d835995d980d55fc4c2f904d8d450e2d648fc00`（NSIS 0.1.9.0）。
- 验证：desktop/tests 308 OK (skipped=3)、根 tests 146 OK (skipped=17)、typecheck rc=0、renderer 59/59；macOS 安装版已装并启动（无设备）、codesign 通过；Windows 11 Arm64 VM 静默安装 + 启动 + 设置页 v0.1.9。
- **已发布**：2026-11-10T10:35:14Z 同时上线 windows/x64 与 macos/arm64；接口 0.1.8→0.1.9 返回 200 且 asset 校验通过，0.1.9 返回 `asset=null`；macOS 0.1.8 客户端检出 0.1.9、0.1.9 显示已最新。证据 `../artifacts/manual-test/publish-019-20261110/report.md`。

## 12. 2026-11-10 0.1.10（iPhone 连接通道，已发布）

- 内容：新增 Windows「iPhone 连接通道」设置（协议 9→10）：Windows 默认 `WPD`，设置页可切 `AFC`，重启保留；`auto` 保持历史 AFC 优先，Tk 行为不变。
- 产物：macOS `desktop/build/Phone-Media-0.1.10-arm64.dmg`，**129,586,917 B**，sha256 `f748921dbd2354f52f2ef8557e019a1e3d44a015090b6cf4da7f3d9ffd68538a`；Windows `desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.10.exe`，**209,171,454 B**，sha256 `c736b56ad8761df9484be8b6dce1d8fa7b0d6129db4e36d27ba87f6fa5f08623`（NSIS 0.1.10.0）。
- 发布：Windows 优先，`--operator hanshousang`；release notes「新增 Windows「iPhone 连接通道」设置：默认使用 WPD，可在设置页切换为 AFC。」；`publishedAt` 为 `2026-11-10T11:51:11Z`（windows/x64）与 `2026-11-10T11:51:19Z`（macos/arm64）；asset URL 为 `http://hanshousang-hss.test.net/phone-media/windows/x64/0.1.10/Phone-Media-0.1.10-x64.exe` 与 `http://hanshousang-hss.test.net/phone-media/macos/arm64/0.1.10/Phone-Media-0.1.10-arm64.dmg`；`publish verify` 两条 OK，发布后已删除服务器 `tmp/` 中本轮两个包。
- 验收：两平台 `currentVersion=0.1.9` 均 200、latestVersion 0.1.10 且 size/sha256 正确，`currentVersion=0.1.10` 均 200 且 `asset=null`；两个 asset 直链下载后 size/sha256 与清单一致；macOS 0.1.9 客户端（`--no-proxy-server`）检出「发现新版本 v0.1.10（当前 v0.1.9），发布于 2026/11/10。」与完整更新说明，0.1.10 客户端显示「已是最新版本 v0.1.10。」，两轮异常 0 / console error 0。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；未点击「下载并安装」（覆盖安装链路由 0.1.5→0.1.6 E2E 覆盖）；Windows 客户端未在发布后回连线上服务（VM 访问不到内网域名）；WPD 实际通道效果未在真实 iPhone 验证。
- 证据：`desktop/artifacts/manual-test/publish-0110-20261110/`（report.md、api/、results/、screenshots/、logs/、runtime-010/、runtime-01010/）。

## 13. 2026-11-11 0.1.12 发布记录（已执行）

- 内容：内置 HarmonyOS `hdc`（macOS 3.2.0b / Windows 3.1.0b）；修复 Windows 无设备时的「幻影鸿蒙设备」；Windows 安装包内置 Apple USB 538.0.0.0 驱动原始包并在设置页展示路径（不自动安装）。0.1.11 未发布，本次直接 0.1.10 → 0.1.12。
- 产物：macOS `desktop/build/Phone-Media-0.1.12-arm64.dmg`，**132,070,019 B**，sha256 `f4c48d364eb20aff29ceb1875c524e1da56dc375afe1263e54163b99e484b90a`（`hdiutil verify` VALID）；Windows `desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.12.exe`，**210,578,538 B**，sha256 `3898c53e59724773ed5df40f5ba996850ada174c03ad6ed7653faa1d26d20120`（NSIS 0.1.12.0）。
- 上传：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/`，服务器复算 sha256 与本地一致；发布后删除服务器 tmp 中这两个包。
- 发布：Windows 优先，`--operator hanshousang`；release notes「内置 HarmonyOS hdc，无需安装 DevEco；修复 Windows 无设备时误显示「幻影鸿蒙设备」；Windows 包内置 Apple USB 538 驱动包，设置页展示路径由用户手动安装。」；`publishedAt` 为 `2026-11-11T02:14:35Z`（windows/x64）与 `2026-11-11T02:14:36Z`（macos/arm64）；asset URL 为 `http://hanshousang-hss.test.net/phone-media/windows/x64/0.1.12/Phone-Media-0.1.12-x64.exe` 与 `http://hanshousang-hss.test.net/phone-media/macos/arm64/0.1.12/Phone-Media-0.1.12-arm64.dmg`；`publish verify` 两条 OK。
- 验收：两平台 `currentVersion=0.1.11` 均 200、latestVersion 0.1.12 且 size/sha256 正确；`currentVersion=0.1.12` 均 200 且 `asset=null`；`platform=linux` 400、`macos&arch=x64` 404、POST 405 且 `Allow: GET`；两个 asset 直链下载后 size/sha256 与清单一致（大文件校验后删除）。macOS 安装版 0.1.11 检出「发现新版本 v0.1.12（当前 v0.1.11），发布于 2026/11/11。」与完整更新说明、按钮「下载并安装」；0.1.12 客户端显示「已是最新版本 v0.1.12。」；两轮 `document.hidden=false`、异常 0、console error 0。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；本轮只验证「检查更新」检出与「已是最新」，未点「下载并安装」（覆盖安装链路由 0.1.5→0.1.6 与 0.1.0→0.1.1 E2E 覆盖）；Windows 客户端未在发布后回连线上（VM 访问不到内网域名）。
- 证据：`desktop/artifacts/manual-test/publish-0112-20261111/`（report.md、api/、results/、screenshots/、harness/、logs/、runtime-0111/、runtime-0112/）。


## 14. 2026-11-11 0.1.13 发布记录（已执行）

- 内容：投屏窗口 7 项交互调整（画质默认原生 + 顶栏展开下拉、连接信息留顶栏、读数与 F3 截屏进底栏、重新连接移入右侧 Dock 并移除右下角关闭、画面贴边无留白、拖拽 APK 安装、F3 截屏）。只改渲染层与 Electron 主进程（APK 事件同时广播到投屏窗口），sidecar / mirror.py / app.py / 契约（协议 11）未变。
- 产物：macOS `desktop/build/Phone-Media-0.1.13-arm64.dmg`，**132,225,114 B**，sha256 `d023ca2adc83c683e37859d5d419be6f0fead348140376b0214b556299b1c863`；Windows `desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.13.exe`，**210,702,980 B**，sha256 `5a6decdaf5049c3d19058932496d79e5d8f093625f2967da810117242b70828a`（NSIS 0.1.13.0）。
- renderer：`dist/assets/index-75BvMkGq.js` `f8b6a47b…`（351,232 B）、`index-BdPRmK-U.css` `69321339…`（71,534 B）；`sidecar.py` `96770e2f…`、`mirror.py` `2fe0f642…`、`app.py` `fbe0dcc0…` 与 0.1.12 相同。
- 发布：Windows 优先，`--operator hanshousang`；release notes「投屏窗口：画质改为默认原生 + 展开选择；连接信息移到底栏并支持 F3 截屏；重新连接移入右侧 Dock；画面贴边无留白；支持拖拽 APK 安装。」；`publishedAt` 为 `2026-11-11T12:30:35Z`（windows/x64）与 `2026-11-11T12:30:35Z`（macos/arm64）；asset URL 为 `http://hanshousang-hss.test.net/phone-media/windows/x64/0.1.13/Phone-Media-0.1.13-x64.exe` 与 `http://hanshousang-hss.test.net/phone-media/macos/arm64/0.1.13/Phone-Media-0.1.13-arm64.dmg`；`publish verify` 两条 OK。
- 验收：两平台 `currentVersion=0.1.12` 均 200、latestVersion 0.1.13 且 size/sha256 正确；`currentVersion=0.1.13` 均 200 且 `asset=null`；`platform=linux` 400、`macos&arch=x64` 404、POST 405；两个 asset 直链下载后 size/sha256 与清单一致。macOS 安装版 0.1.12 检出「发现新版本 v0.1.13（当前 v0.1.12），发布于 2026/11/11。」与完整更新说明、按钮「下载并安装」；0.1.13 客户端显示「已是最新版本 v0.1.13。」；两轮 `document.hidden=false`、异常 0、console error 0。安装版 `--self-check`（真实 Android `d490e50d`）PASS：`durationMs=4208`、协议 11、1 设备 / 100 项 / 28 缩略图 / 失败 0、10 项 checks 全 true、`lastError=null`。
- Windows：0.1.13 安装器在 Windows 11 IoT Enterprise LTSC 2024 Arm64 VM（QEMU/HVF）静默安装，`COPY_EXIT=0`、`INSTALL_EXIT=0`、`INSTALLED=yes`；启动后设置页显示「当前版本 v0.1.13」。VM 无 USB 透传，未重跑真实设备 `--self-check`，也未验证 Windows 投屏窗口。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；本轮只验证「检查更新」检出与「已是最新」，未点「下载并安装」（覆盖安装链路由 0.1.5→0.1.6 E2E 覆盖）；Windows 客户端未回连线上服务（VM 访问不到内网域名）；真实有效 APK 安装、Finder 真实鼠标拖入、iPhone 投屏未回归。
- 证据：`desktop/artifacts/manual-test/mirror-ux-20261111/`（改版实现与真机布局/交互验证）、`desktop/artifacts/manual-test/publish-0113-20261111/`（report.md、api/ 待补、results/、screenshots/、selfcheck/、logs/）。

## 15. 2026-11-16 0.1.17 发布记录（已执行）

- 内容：修复「点击切换设备无效」：`desktop/python/mirror.py` 把阻塞的 `session.start()` 移出管理器锁（锁内只登记会话与 `_starting`，启动中 `status()` / `stop()` 立即返回，`stop()` 只登记取消），`desktop/python/sidecar.py` 新增单线程 `_MIRROR_EXECUTOR` 并把 `mirror.start` 移出 2 线程控制池；协议仍 16，main / preload / 契约 / 渲染层 / `app.py` 未改。
- 产物：macOS `desktop/build/Phone-Media-0.1.17-arm64.dmg`，**156,803,642 B**，sha256 `bfeb2ef36abcfe3ec8cfac875ff946ee345af04a1db60e84cfe988cdce8f078a`（`hdiutil verify` VALID）；Windows `desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.17.exe`，**210,779,626 B**，sha256 `2116adeb0a06573b4cf77fb1491455d17b8f1108e848166097cfe37dc9fcc433`（NSIS 0.1.17.0）。
- 发布前恢复：线上 `frontend-server.mjs` 已被其他项目覆盖、update 路由整段丢失（接口 404）；按 §2 重新打补丁（备份 `frontend-server.mjs.bak-update-restore-20261116-201544`，重启后前端 PID 69608），接口恢复 200 后发布。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0117/`，服务器复算 sha256 与本地一致；Windows 包在服务器改名 `Phone-Media-0.1.17-x64.exe`；Windows 优先，`--operator hanshousang`；release notes「修复投屏启动时阻塞设备切换：投屏启动移出设备锁、镜像启动使用独立执行池，启动中关闭投屏不再卡住设备切换。」；`publishedAt` 为 `2026-11-16T12:39:31Z`（windows/x64）与 `2026-11-16T12:39:58Z`（macos/arm64）。
- 验收：`publish verify` 两条 OK；两平台 `currentVersion=0.1.16` 均 200、latestVersion 0.1.17 且 size/sha256 正确，`currentVersion=0.1.17` 均 200 且 `asset=null`；两个 asset URL HEAD 200 且 Content-Length 正确，服务器完整下载后 size/sha256 与清单一致（下载后已删除）。
- CR：`desktop/artifacts/code-review-20261116/report-release.md`（发布就绪度，P0/P1=0，唯一 P2 为文档表述，已修）与 `report-python.md`（并发修复复核，P0/P1/P2=0）；本地 `desktop/tests` 521 OK (skipped=3)、`test:renderer` 191/191。
- 限制：更新通道仍为明文 HTTP；两平台仍未签名；客户端只验证 macOS 安装版 0.1.17「检查更新」显示「已是最新版本 v0.1.17。」（未点「下载并安装」，覆盖安装链路由 0.1.5→0.1.6 等历史 E2E 覆盖），也未在 Windows 客户端回连线上服务。
- 证据：`desktop/artifacts/code-review-20261116/`、`desktop/artifacts/manual-test/device-switch-20261116/`、`desktop/artifacts/manual-test/publish-0117-20261116/`（report.md、harness、results、screenshots）。

## 16. 2026-11-17 0.1.18 发布记录（已执行）

- 内容：协议 17；修复 Windows iPhone QuickTime USB 原型的普通读超时误断连、USB 恢复失败无可见提示和 `.pyc` 绕过依赖源码校验。恢复警告由主进程独立提示，不依赖已关闭的投屏窗口；不自动安装采集驱动，不挂载开发者镜像。
- macOS arm64：`desktop/build/Phone-Media-0.1.18-arm64.dmg`，**156,780,083 B**，SHA-256 `e90cfbe05d9f2fbc00902bfad043bd0a014d10b001f7369cac2600fc99cafb27`；应用 ad-hoc 签名、dmg 校验与包内版本 0.1.18 通过。
- Windows x64：`desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.18.exe`，**210,741,706 B**，SHA-256 `009a7e4fa82f7f0447a0eb4dead2d3d0ab9f75a12a6dd1f68276379330b822ee`，NSIS 0.1.18.0；暂存目录包含经固定哈希校验的 PyUSB 用户态源码，不包含 libusb0 内核过滤驱动，`.pyc` 为 0。
- 验证：两平台包内 Python、渲染层、主进程和共享 Provider 与源码逐字节一致；桌面 Python 离线套件 515 项（512 通过、3 跳过，另排除 13 项真机测试），根套件 180 项（163 通过、17 跳过），前端/主进程纯逻辑 196 项、更新服务 6 项、类型检查、生产构建、语法、Smoke、shell 与暂存区 `diff --check` 通过。
- 发布：先核对两个上传文件的完整 SHA-256 和大小，再使用现有 `publish.mjs --root .../app/update-service-data` 原子发布；Windows `publishedAt=2026-11-17T03:58:21Z`，macOS `publishedAt=2026-11-17T03:58:22Z`。未重启或改写服务器业务代码。
- 线上验收：两平台 `currentVersion=0.1.17` 返回 0.1.18 和正确元数据，`currentVersion=0.1.18` 返回 `asset=null`；HEAD Content-Length 正确；两条正式 HTTP 下载流的完整大小与 SHA-256 均与本地产物一致；linux→400、未发布 macos/x64→404、POST→405（Allow: GET）。
- 限制：未覆盖安装或重启本机在用应用；未在 Windows 原生运行安装器、采集驱动或真实 iPhone 投屏；不能把离线协议/包验证当作 Windows 真机通过。Windows 安装器未签名、macOS 仅 ad-hoc 签名，更新接口仍为明文 HTTP 且清单未独立签名。
- 旧 macOS 构建已保留在 `desktop/artifacts/manual-test/publish-0118-20261117/backup/macos-build-0117/`；正式旧版服务器资产保留不变。

## 17. 2026-11-17 0.1.19 发布记录（已执行）

- 内容：协议 18；macOS iPhone 新增 AFC 一级目录轻量指纹，有变化时刷新，保留 15 秒完整核对。两平台区分媒体列表检查时间和实际扫描时间，修复扫描过程中再次新增媒体被扫描后指纹掩盖的问题。Windows AFC/WPD 读取方式不变，不启用目录探测。
- macOS arm64 复用本机已安装验收的同一 dmg：`desktop/build/Phone-Media-0.1.19-arm64.dmg`，**156,812,232 B**，SHA-256 `12d92aa5ce79f9bb1fd92a0de04650bfbf8aab646d7615de132b34e6e2979c4e`。重新核对签名、源码一致性、镜像完整性及哈希，未重新生成不同内容的同版本 Mac 包。
- Windows x64 新构建：`desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.19.exe`，**210,736,372 B**，SHA-256 `a18f6df3ce8e24601b2bfb3daa32334ca79b7c7c1e546f18b2fca9de08e78871`；NSIS 0.1.19.0，197 秒完成。暂存 Python、渲染层、主进程和 Provider 与工作区逐字节一致，字节码缓存为 0；旧暂存目录已保留。
- 发布前验证：桌面 Python 520 项（517 通过 / 3 跳过，另排除 13 项真机操作测试）、根套件 191 项（174 通过 / 17 跳过）、前端 201 项、更新服务 6 项、类型检查、Python 语法、根 Smoke、shell 和 `git diff --check` 通过。
- 上传后在服务器对两份安装包完整复算大小与 SHA-256，通过后先 Windows 再 macOS 原子发布；两平台 `publishedAt` 均为 **2026-11-17T06:30:57Z**（北京时间 14:30:57），`publish verify/list` 通过，正式旧版资产保留。
- 线上验收：两平台 `currentVersion=0.1.18` 返回 0.1.19 及正确元数据，`currentVersion=0.1.19` 返回 `asset=null`；HEAD 与实际完整 HTTP 下载大小、SHA-256 均与本地产物一致；linux→400、macos/x64→404、POST→405（Allow: GET）。
- 边界：发布阶段未重启本机应用、未改写或重启服务器业务代码、未提交或推送 Git。Mac 本机 0.1.19 已在先前安装阶段目视验收真实 Android 100 项和新时间显示；真实 iPhone 变化检测仅覆盖此前同源 Provider/sidecar 的手动截图验证，未在安装版重复。Windows 为 macOS 交叉构建，未原生安装或做真机验收。HTTP / 无独立清单签名、Windows 未签名、Mac ad-hoc 签名等限制不变。
- 证据：`desktop/artifacts/manual-test/publish-0119-20261117.WVdgXU/`，先前本地安装记录 `desktop/artifacts/local-install-20261117.VQQG3Q/`。


## 18. 2026-11-23 0.1.23 发布记录（已执行）

- 内容：协议 19；修复「点开图片详情后媒体列表刷新变慢」——删除渲染层预览松弛（原先预览打开时自动档与固定档都不低于 7 秒），预览不再影响刷新节奏。Tk 主应用不受影响。
- 服务端：域名 `hanshousang-hss.test.net` 已迁到新主机 `10.89.36.28`（hostname `anduyinv04w-SHSHANGHAI01AM`，SSH `-p 32128 anduyin@proxy.test.net`）。`/Users/anduyin/charles_goods_data/app/frontend/frontend-server.mjs` 再次被覆盖，update 路由整段丢失（接口 404）；先备份为 `frontend-server.mjs.bak-update-restore-20261123-112159`，再按 §2 补回 `createUpdateService` 集成，并在 update 分支注册 `response.once('finish')` 输出 `[update-access] <iso> <remote> "GET <url>" <status> <ms>`（长期保留）。`node --check` 通过后 kill 旧进程，supervisor 自动拉起（新 pid 82430，文件 sha256 `54335c5774ab0e00866bf51cd311eb69b7778e21f546eb255e56d8fb2a854ff8`）。
- 构建：`npm version 0.1.23 --no-git-tag-version`；`npm run build` 产物未变（`index-BaOtGddr.js` `458d8731…` / `index-D3f2-63A.css` `80dfdd0e…`）。macOS `package_macos_app.sh --no-build` + `package_macos_dmg.sh` → `desktop/build/Phone-Media-0.1.23-arm64.dmg` **157,089,430 B** sha256 `89db1a47a3dc2a02474acebd81e6063511df9b2a34d0642772a99163835fe966`。Windows `package_windows_app.sh --no-build --wpd-helper-dir artifacts/windows-desktop-20261103/wpd-helper/bin/wpd` → `Phone Media Setup 0.1.23.exe` **210,946,276 B** sha256 `b2f8aa10c700af62d53f8a02215e886eaa07d1640719e4bf48cdcff4cba41639`（NSIS 0.1.23.0，218 秒，staging 724M）。
- 发布前线上清单：macos 0.1.19（2026-11-17T06:30:57Z、156,812,232 B、`12d92aa5…`）、windows 0.1.21（2026-11-17T09:03:12Z、210,759,740 B、`2de8ebff…`）。上传到服务器 `tmp/` 后复核大小与 SHA-256 一致，先 Windows 后 macOS 原子发布；两平台 `publishedAt` 均为 **2026-11-23T03:23:32Z**，notes 为「修复点开图片详情后媒体列表刷新变慢：预览不再把刷新间隔放慢到 7 秒。包含 0.1.20 起此前版本的全部改进。」；`publish list/verify` 通过。
- 线上验收：两平台 `currentVersion=0.1.22` 返回 200、latestVersion 0.1.23、size/sha256 正确、`Content-Type: application/json; charset=utf-8`、`Cache-Control: no-store`；`currentVersion=0.1.23` 返回 200 且 `asset=null`；linux→400；POST→405（Allow: GET）；两个 asset 实际下载大小与 SHA-256 与清单一致。
- 客户端 E2E（安装版 0.1.22 → 0.1.23，macOS）：检查更新显示「发现新版本 v0.1.23（当前 v0.1.22），发布于 2026/11/23。」与更新说明；点「下载并安装」→「正在下载并校验安装包，最多需要几分钟…」→ 6.0 秒后「安装包已下载并通过校验，应用将退出并自动覆盖安装，完成后会重新打开。」→ 应用退出（`update.log`：`wait for app exit pid=69545`、`installed; relaunching`）→ 0.1.23 自动重开；安装版 renderer / `app.py` / `sidecar.py` 与 build、仓库逐字节一致，`codesign` 通过、`.pyc` 0、无 dmg 挂载残留。
- **本机网络限制（必须披露）**：本机 Clash 处于 GLOBAL 模式（系统代理 `127.0.0.1:7897`），会把内网域名经海外节点按公网 DNS 解析并返回 `easyname` 404（已用相同请求头经该代理复现 404，直连为 200）；客户端 E2E 因此用 Chromium `--no-proxy-server` 直连生产服务。服务端 `[update-access]` 日志确认请求到达并返回 200。真实用户网络若同样把该域名代理到公网节点，会看到「更新服务尚未发布当前平台的版本」，需要把域名加入直连规则。
- 边界：Windows 安装器本次只重建并核对包内字节一致（staging 与仓库逐字节一致），未在 Windows VM 重装或重跑真实设备 `--self-check`；更新通道仍为明文 HTTP，两平台与清单均未签名。
- 证据：`desktop/artifacts/manual-test/update-push-20261123/`（`report.md`、`results/check-update.json`、`results/download-install.json`、`screenshots/`、`harness/`、`logs/`）。

## 19. 2026-11-26 0.1.24 发布记录（已执行）

- 内容：协议仍 20；自 0.1.23 以来累积的用户可见改进：图片预览标注（箭头/画框、6 色），点「完成」自动复制标注图并删除标注工具栏多余的「复制」；iPhone 投屏支持触控板滚动与 F3 截屏、USB 控制默认开启、默认窗口加大并移除顶部控制横幅；无投屏时手机→电脑剪贴板自动同步、投屏断开自动退出；打开图片详情不再放慢媒体列表刷新。只涉及渲染层 / Electron 主进程 / 桌面 Python，Tk 主应用不受影响。
- macOS arm64：`desktop/build/Phone-Media-0.1.24-arm64.dmg`，**157,074,264 B**，SHA-256 `0cbdc2bc531f1a887f61d39c9464e803dcfd18a935124f5a65e5df6c01496695`（`hdiutil verify` VALID；dmg 内版本 0.1.24；包内 renderer `index-gyBHyKOU.js` `e5490592…` / `index-CkQ-kdVo.css` `3e24f623…` 与仓库逐字节一致）。
- Windows x64：`desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.24.exe`，**210,976,156 B**，SHA-256 `fceeb432e47e5d398f03126e75d2b5a971fb1b14780ef3e10c332ccc303a30ae`（NSIS 0.1.24.0，构建 206 秒，staging 724M，`.pyc` 0；包内 renderer 与仓库一致，`app.py` `a99e4367…`、`sidecar.py` `de82eec2…`）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0124/`，服务器复算大小与 SHA-256 和本地一致；Windows 包在服务器改名 `Phone-Media-0.1.24-x64.exe`；Windows 优先，`--operator hanshousang`；release notes「新增图片标注（箭头/画框、6 色，点「完成」自动复制带标注的图片）；iPhone 投屏支持触控板滚动与 F3 截屏、USB 控制默认开启、默认窗口加大并移除顶部控制横幅；无投屏时手机→电脑剪贴板自动同步，投屏断开后自动退出；修复打开图片详情后媒体列表刷新变慢。」；`publishedAt` 为 `2026-11-26T09:54:15Z`（windows/x64）与 `2026-11-26T09:54:28Z`（macos/arm64）。首次发布时 notes 文件尾随换行被写入清单，随后用无换行 notes 以同版本同文件幂等重发，`publishedAt` 保留、清单已无尾随换行。
- 线上验收：`publish verify` 两平台 OK、`publish list` asset=ok；两平台 `currentVersion=0.1.23` 均返回 200、latestVersion 0.1.24 且 size/sha256 与产物一致，`currentVersion=0.1.24` 均返回 200 且 `asset=null`；linux→400、macos&arch=x64→404、POST→405（Allow: GET）；两个 asset HEAD 200 且 Content-Length 正确（Windows 210,976,156 / macOS 157,074,264）。
- 限制（本轮按用户要求「不用回归测试」）：未做客户端安装版「检查更新 / 下载并安装」E2E，未在 Windows VM 重装安装器或重跑真实设备 `--self-check`；在线验收只覆盖接口清单与 asset HEAD（服务端发布时已按清单逐文件复核 SHA-256）。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。发布阶段未重启本机应用、未重启服务器业务代码、未提交 git。
- 证据：`desktop/artifacts/manual-test/publish-0124-20261126/`（`report.md`、`results/local-artifacts.txt`、`results/server-verify.txt`、`results/api-check.txt`、`logs/release-notes.txt`）。

## 20. 2026-11-27 0.1.25 发布记录（已执行）

- 内容：协议仍 20；自 0.1.24 以来累积的用户可见改进：投屏新增录屏（开始/停止，结束后复制到剪贴板或另存为 MP4；直接封装原始视频流无需二次编码，单段最长 30 分钟或 500 MB，画面旋转自动结束，超过 150 MB 时提示另存）；Windows 版 iPhone 投屏新增纯 USB CoreDevice 通道（iOS 27+ HEVC 硬件解码 + 触控/滚轮/按键/中文输入/剪贴板，无需额外驱动或管理员权限；未内置运行时时回退 QuickTime USB H.264）；「投屏」入口不再依赖实验开关，设置页「显示实验入口」只控制「自动化脚本」。只涉及渲染层 / Electron 主进程 / 桌面 Python，Tk 主应用不受影响。
- 版本：`npm version 0.1.25 --no-git-tag-version`（`desktop/package.json` 与 `package-lock.json` 均 0.1.25）；renderer 沿用 2026-11-27 11:03 构建的 `index-BwHj1GLH.js`（394,961 B，sha256 `e6f3aeb7…`）/ `index-BKLyism6.css`（72,154 B，`79722c43…`）。
- 新增 Windows CoreDevice 运行时：`desktop/artifacts/coredevice-runtime-win32`，55 MB / 2451 文件，`manifest.json` 为 `platform=win32`、`arch=AMD64`、`python=3.12`、`pymobiledevice3=11.52.1`；构建时绕开本机代理直连 PyPI/files.pythonhosted（代理约 342 KB/s 且 urllib 并发会截断导致 hash mismatch，直连约 2.1 MB/s），并预置 wheel / copyleft 源码缓存。安装包内该目录与源目录 `diff -rq` 完全一致。
- macOS arm64：`desktop/build/Phone-Media-0.1.25-arm64.dmg`，**157,098,677 B**，SHA-256 `12945ab1a1c78e34c6e0e6eb272008bae08da1cce10c0f766e31e3edbeab8566`（`hdiutil verify` VALID、dmg 内版本 0.1.25、`codesign --verify --deep --strict` 通过、包内 `.pyc` 0；包内 renderer / `app.py` `a99e4367…` / `sidecar.py` `518ae7c6…` 与仓库逐字节一致）。
- Windows x64：`desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.25.exe`，**224,008,805 B**，SHA-256 `5d99c26e6913c0c4338924a42aaabf8a2c536602d7dd840de801b6f65bced0fb`（NSIS 0.1.25.0，构建 301 秒，staging 779M，`.pyc` 0；包内 `sidecar.py`、`mirror_recorder.py`、renderer 与仓库一致）。**首次构建 EXIT=1**：自检把上游合法的 0 字节 `site-packages/pymobiledevice3/__init__.py` 当成缺文件；已在 `package_windows_app.sh` 增加只判存在的 `check_present()` 并用它替换该行检查，重建后 EXIT=0。
- 上传与发布：`scp -P 32128` 到服务器 `/Users/anduyin/charles_goods_data/tmp/pmd-0125/`，服务器复算大小与 SHA-256 和本地一致；Windows 包在服务器改名 `Phone-Media-0.1.25-x64.exe`；Windows 优先，`--operator hanshousang`；release notes 为 `logs/release-notes.txt`（628 B，无尾随换行）；`publishedAt` 为 `2026-11-27T09:02:16Z`（windows/x64）与 `2026-11-27T09:02:17Z`（macos/arm64）；发布后删除服务器 tmp 目录。
- 线上验收：`publish verify` 两平台 OK、`publish list` 两条 asset=ok；两平台 `currentVersion=0.1.24` 均返回 200、latestVersion 0.1.25 且 size/sha256 与产物一致，`currentVersion=0.1.25` 均返回 200 且 `asset=null`；linux→400、macos&arch=x64→404、POST→405（Allow: GET）；两个 asset HEAD 200 且 Content-Length 正确（Windows 224,008,805 / macOS 157,098,677）。共 17 项全部 PASS。
- 限制（本轮按用户要求「不用回归」）：未做客户端「检查更新 / 下载并安装」E2E，未在 Windows VM 重装安装器，未跑真实设备 `--self-check`；本机安装版仍是 0.1.24，未重装 0.1.25。Windows iPhone 纯 USB CoreDevice 通道与投屏录屏均无本轮真机验证（Windows + iPhone 端到端从未验证）。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。发布阶段未重启本机应用、未重启服务器业务代码、未提交 git。
- 证据：`desktop/artifacts/manual-test/publish-0125-20261127/`（`report.md`、`results/local-artifacts.txt`、`results/api-check.txt`、`results/server-verify.txt`、`logs/release-notes.txt`、`logs/publish.log`、`logs/package-windows.log`）。


## 21. 2026-12-02 0.1.26 发布记录（已执行）

- 内容：协议仍 20；自 0.1.25 以来累积的用户可见改动：iPhone 投屏新增手机声音（USB 采集，投屏 Dock 声音按钮可随时开关，首次使用按系统提示允许音频采集）；设备列表不再显示已离线设备（只隐藏 `offline` / `离线`，未授权/等待授权仍显示）；修复 iPhone 投屏声音首次授权等待超时与音频连接异常提示；设置 → AI / MCP 新增 iPhone 投屏（静态实现）。只涉及渲染层 / Electron 主进程 / 桌面 Python，Tk 主应用不受影响。
- 版本：`npm version 0.1.26 --no-git-tag-version`（`desktop/package.json` 与 `package-lock.json` 均 0.1.26）；`npm run typecheck` rc=0、`npm run test:renderer` 267/267、`npm run build` 通过；renderer `index-BvovepSy.js`（403,840 B，sha256 `b184e257…`）/ `index-BKLyism6.css`（72,154 B，`79722c43…`）。
- macOS arm64：`desktop/build/Phone-Media-0.1.26-arm64.dmg`，**157,132,799 B**，SHA-256 `4181603b2433ea00748439206cc3fb964bc41b4dfd3240239fff0ff720296066`（`hdiutil verify` VALID、dmg 内版本 0.1.26、包内 `app.py` `a99e4367…`、`sidecar.py` `b500d7db…`、`main.js` `b9e33cc7…`、`codesign --verify --deep --strict` 通过、`.pyc` 0）。
- Windows x64：`desktop/artifacts/windows-desktop-20261103/build/installer/Phone Media Setup 0.1.26.exe`，**224,069,819 B**，SHA-256 `050571e15728746eba688603e9a3afe29b7058fe1c890263329ccd8f3a85f8c3`（NSIS 0.1.26.0，构建 251 秒，staging 779 MB，`.pyc` 0；命令 `bash scripts/package_windows_app.sh --no-build --wpd-helper-dir artifacts/windows-desktop-20261103/wpd-helper/bin/wpd`）。
- 上传与发布：`scp -P 32128` 两个产物到服务器 `/Users/anduyin/charles_goods_data/tmp/`（未建子目录），服务器发布时复算 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`；release notes「iPhone 投屏新增手机声音：投屏窗口的声音按钮可随时开关，声音经 USB 采集播放到电脑；首次使用按系统提示允许音频采集。设备列表不再显示已离线的设备，只保留在线设备。修复 iPhone 投屏声音首次授权等待超时与音频连接异常提示；设置 - AI / MCP 新增 iPhone 投屏支持。」；`publishedAt` 为 `2026-12-02T03:04:48Z`（windows/x64）与 `2026-12-02T03:04:49Z`（macos/arm64）；发布后删除服务器 tmp 副本。
- 线上验收：`publish verify` 两平台 OK、`publish list` 两条 `asset=ok`；两平台 `currentVersion=0.1.25` 均返回 200、latestVersion 0.1.26 且 size/sha256 与产物一致，`currentVersion=0.1.26` 均返回 200 且 `asset=null`；两个 asset HEAD 200 且 Content-Length 正确（Windows 224,069,819 / macOS 157,132,799）；响应头 `Cache-Control: no-store`。
- 本机安装与清理：退出旧实例（含 artifacts 中残留的旧备份实例），把 `/Volumes/ExtSSD/Applications/Phone Media.app` 覆盖为 0.1.26（版本、`codesign`、`.pyc` 通过）；删除 9 个旧 `.app` 备份（约 2.6 GB）、7 个旧 `.dmg`（约 1 GB）与 25 个旧 `Setup*.exe`（含 0.1.12-pre-uninstall-fix，约 5.4 GB），只保留安装版、`desktop/build/Phone Media.app`、0.1.26 dmg/exe 及 sha256 文件；未删除源码与报告。
- 限制（本轮按用户要求「不用测试」）：未做客户端「检查更新 / 下载并安装」E2E，未在 Windows VM 重装安装器，未跑真实设备 `--self-check`；安装版只做版本 / 签名 / `.pyc` 校验。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。发布阶段未重启服务器业务代码。发布后按用户要求把全部源码、测试与文档提交并推送到 GitHub `main`（提交 `3cbb291`）。
- 证据：`desktop/artifacts/manual-test/publish-0126-20261202/`（`report.md`、`results/api-check.txt`、`results/server-verify.txt`）。

## 22. 2026-12-09 0.1.33 发布记录（已执行）

- 内容：修复 iPhone 投屏控制与画面会话抢占导致的控制连接失败（视频首帧成功后才预连控制，自动重试延长到 6 次/约 22.5 秒）；同时包含 0.1.32 的 iPhone 触控板原生双指滚动与 0.1.31 的 SPS 低延迟 VUI。协议仍 20，未改 `app.py`。
- 版本与构建：`desktop/package.json` 0.1.33；`npm run typecheck` rc=0、`npm run test:renderer` 299/299、`desktop/tests` 672 OK (skipped=8)、`npm run build` 通过。安装版 `/Applications/Phone Media.app` 0.1.33，`codesign --verify --deep --strict` 通过、`.pyc` 0；renderer `index-DwQIW9Cm.js`（414,895 B，sha256 `a0714e341e313aa8e72fbc7f8dd39609f240ca1e5abdc30e4773a1ad08e5c7ff`）/ `index-B7lk8kv6.css`（72,313 B，`e5ac2a8b…`）、`python/mirror.py` `a9f70aee…`、`python/sidecar.py` `87e315c2…`。
- macOS arm64：`desktop/build/Phone-Media-0.1.33-arm64.dmg`，**157,162,869 B**，sha256 `c512e603bfbc04248750f4a929db910da8187af65ef4c79282545cefbda55d6b`；`hdiutil verify` VALID、dmg 内版本 0.1.33。
- 上传与发布：`scp -P 32128` 到 `anduyin@proxy.test.net` 的 `/tmp/`，服务器复算 sha256 一致；`publish.mjs publish --root /Users/anduyin/charles_goods_data/app/update-service-data --platform macos --arch arm64 --version 0.1.33 --file /tmp/Phone-Media-0.1.33-arm64.dmg --operator hanshousang` 成功；`publishedAt` **2026-12-09T05:50:26Z**，asset `http://hanshousang-hss.test.net/phone-media/macos/arm64/0.1.33/Phone-Media-0.1.33-arm64.dmg`。发布后清理服务器 `/tmp` 副本。
- 线上验收：`publish list` / `verify` OK（macOS 0.1.33、Windows 0.1.26）；接口 `currentVersion=0.1.31` 返回 200、latestVersion 0.1.33、size/sha256 与产物一致；`currentVersion=0.1.33` 返回 200 且 `asset=null`；asset HEAD 200 且 Content-Length 157,162,869；完整下载 sha256/大小一致且 `hdiutil verify` VALID；`Cache-Control: no-store`。
- 证据：`desktop/artifacts/manual-test/publish-0133-20261209/`（`report.md`、`results/api-latest.json`、`results/api-headers.txt`、`results/publish-list-verify.txt`、`results/asset-head.txt`、`results/download-verify.txt`、`results/local-artifact.txt`、`logs/server-tmp-cleanup.txt`）。
- 限制：Windows 因本机缺 Electron Windows zip、Windows runtime 与 WPD helper 资产未构建，windows/x64 仍为 0.1.26；本轮未做客户端「检查更新/下载并安装」E2E；真实 iPhone 控制连接 E2E 因设备当时离线、之后用户明确「不用回测」而未完成，不能宣称真机通过。更新通道仍为明文 HTTP、清单未独立签名；macOS 仅 ad-hoc 签名、Windows 安装器未签名。

## 23. 2026-12-11 0.1.38 发布记录（已执行）

- 内容：Windows 与 macOS 功能对齐。Windows 新增 MCP 与系统 OCR、iOS 应用安装（CoreDevice/库 API/ideviceinstaller 回退）、iPhone 投屏画质设置、WPD 安装入口收紧；修复独立复核 P1：Windows iPhone CoreDevice 画面/控制共用 helper，`_mcp_ios_session` 复用 unified control channel，Windows `video_mode` 允许 MCP 截图/触点。macOS 同步包含上述修复。协议仍 20。
- 产物：macOS `desktop/build/Phone-Media-0.1.38-arm64.dmg`，**157,226,990 B**，sha256 `a1cd3a7af076ad87f597e6bc0d359630911c20a57b964ef053740d5ffae7dff5`（`hdiutil verify` VALID、dmg 内版本 0.1.38、`codesign --verify --deep --strict` 通过、`.pyc` 0）；Windows `desktop/artifacts/windows-build-20261211/installer/Phone Media Setup 0.1.38.exe`，**224,090,391 B**，sha256 `0444cc5be8d800ddd7a07fe001fef68c25efe3f292e05582bfb3687e433ac0dd`（NSIS 0.1.38.0，构建 286 秒，staging 779 MB，`.pyc` 0；preflight 51 PASS / 0 FAIL）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0138/`，服务器复算大小与 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；`publishedAt` 均为 **2026-12-11T14:02:16Z**；`publish verify` 两条 OK。
- 线上验收：两平台 `currentVersion=0.1.37` 均返回 200、latestVersion 0.1.38 且 size/sha256 与产物一致，`Cache-Control: no-store`；`currentVersion=0.1.38` 返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（Allow: GET）；两个 asset HEAD 200 且 Content-Length 正确；两个 asset 完整下载后 size/sha256 与清单一致。
- 限制：未在 Windows 真机/VM 安装或运行 0.1.38，Windows OCR/MCP/iOS 安装/画质均无 Windows 真机证据；Windows iPhone 投屏仍无声音，1080p/720p 仅显示缩放；未做客户端「检查更新/下载并安装」E2E。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0138-20261211/`（`report.md`、`results/api-windows.json`、`results/api-macos.json`、`results/asset-downloads.txt`）。

## 24. 2026-12-11 0.1.39 发布记录（已执行）

- 内容：0.1.38 独立复核 P2 收尾。iOS 安装库 API 流式失败/`--no-streaming` 时改为分块 AFC 上传 `/PublicStaging/pymobiledevice3` 再 `send_package()`，不再整包读内存，并按 bundle id 选择 `Install`/`Upgrade`；iOS 安装临时目录删除失败重试并记录类型，启动后清扫 6 小时前的 `pmd-ios-app-*`；Windows OCR 临时目录按 1 小时年龄清扫，启动与每次 OCR 前执行，失败只记事件不含文字。协议仍 20。
- 验证：`npm run typecheck` rc=0；`test:renderer` 307/307；`test:mcp` 24/24；`desktop/tests` 724 OK (skipped=9，macOS 宿主)；根 `tests` 211 OK (skipped=17)；`npm run build` 通过。安装版 0.1.39 `codesign --verify --deep --strict` 通过、`.pyc` 0、包内文件与仓库逐字节一致。`--self-check` 未通过：当时仅连接一台 HDC Offline 的鸿蒙设备，没有 Android/iPhone 在线，自动选中后读不到媒体（30,480 ms 超时）；0.1.38 在 Android 在线时曾 10/10 PASS，不视为 0.1.39 代码回归。
- 产物：macOS `desktop/build/Phone-Media-0.1.39-arm64.dmg`，**157,224,528 B**，sha256 `c3700bcf99cfee170b9487620e4ea848fea0c7cf1d9172be63b58ce3ce860be1`（`hdiutil verify` VALID、dmg 内版本 0.1.39）；Windows `desktop/artifacts/windows-build-20261211/installer-0.1.39/Phone Media Setup 0.1.39.exe`，**224,029,335 B**，sha256 `4a5eeb43edd63b6afce5cf728c6100bed7187a809a88be40608c463fae1855b2`（NSIS 0.1.39.0，构建 197 秒，staging 779 MB，`.pyc` 0）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0139/`，服务器复算大小与 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；`publishedAt` windows/x64 **2026-12-11T14:53:58Z**、macos/arm64 **2026-12-11T14:53:59Z**；`publish verify` 两条 OK、`publish list --json` assetExists=true。
- 线上验收：两平台 `currentVersion=0.1.38` 均返回 200、latestVersion 0.1.39 且 size/sha256 与产物一致；`currentVersion=0.1.39` 返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（Allow: GET）；两个 asset HEAD 200，Content-Length 224,029,335 / 157,224,528，Cache-Control immutable；完整下载后 size/sha256 与清单一致。
- 限制：未在 Windows 真机/VM 安装或运行 0.1.39；Windows OCR/MCP/iOS 安装/画质仍无 Windows 真机证据；Windows iPhone 投屏仍无声音，1080p/720p 仅显示缩放；本机没有 Android/iPhone 在线，安装版自检未通过；未做客户端「检查更新/下载并安装」E2E。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0139-20261211/`（`report.md`、`results/api-windows.json`、`results/api-macos.json`、`results/asset-downloads.txt`、`logs/server-verify.log`）。


## 25. 2026-12-12 0.1.40 发布记录（已执行）

- 内容：Windows 版 iPhone 投屏新增手机声音（AAC-ELD，设置开启后 worker 启动第二个 DisplayService 音频流，父会话用包内 FFmpeg 流式 Matroska 解码 PCM）；worker 用 RTP 时间戳差值自动识别 480/512 samples 帧长并先发配置包，识别不出回退 480；音频失败原因经 `AUDIO_ERROR_FLAG` 透传，FFmpeg 在 `-loglevel error` 下任何 stderr 行只降级音频、不影响画面。修复 Windows 安装器在卸载留下空目录时把 `.`/`..` 误判为现有文件、导致重装中止；卸载末尾追加 `RMDir /REBOOTOK`。协议仍 20。
- 产物：macOS `desktop/build/Phone-Media-0.1.40-arm64.dmg`，**157,234,937 B**，sha256 `8d36ba61ee52d76ca7f86ae2824f8f77ad2946d902244bca76c48be1f7f05a6d`（`hdiutil verify` VALID、dmg 内版本 0.1.40、`codesign --verify --deep --strict` 通过、`.pyc` 0）；Windows `desktop/artifacts/windows-build-20261211/installer-0.1.40-final2/Phone Media Setup 0.1.40.exe`，**224,030,794 B**，sha256 `dcefaa918abcf2b88c4663b1fb4003376157d83f2b06eb8ce486dd6d3e35e547`（NSIS 0.1.40.0，构建 200 秒，staging 779 MB，`.pyc` 0）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0140/`，服务器复算大小与 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；`publishedAt` windows/x64 **2026-12-12T02:35:57Z**、macos/arm64 **2026-12-12T02:36:08Z**；`publish verify` 两条 OK、`publish list` 两条 asset=ok。发布后删除服务器 tmp 副本。
- 线上验收：两平台 `currentVersion=0.1.39` 均返回 200、latestVersion 0.1.40 且 size/sha256 与产物一致，`Cache-Control: no-store`；`currentVersion=0.1.40` 均返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（Allow: GET）；两个 asset HEAD 200，Content-Length 224,030,794 / 157,234,937，Cache-Control immutable；完整下载后 size/sha256 与清单一致；下载后的 dmg 再次 verify、版本、codesign、`.pyc` 检查通过。
- 限制：未在 Windows 真机 + iPhone 上验证投屏声音、480/512 实际帧长、音轨同步与可听声音；Windows 安装器只在 Windows 11 Arm64 VM 完成安装/启动/卸载；未做客户端「检查更新/下载并安装」E2E。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0140-20261212/`（`report.md`、`results/api-windows.json`、`results/api-macos.json`、`results/headers-*.txt`、`results/publish-verify.txt`、`results/asset-downloads.txt`、`results/local-artifacts.txt`、`results/release-notes.txt`）。

## 26. 2026-12-12 0.1.41 发布记录（已执行）

- 内容：Android 投屏新增左右边缘滑动返回（左右各 6% 起手区，朝中心位移 ≥18%、纵向偏移 ≤max(6%, dx*0.6)、900 ms 内完成）；Esc 改为返回（Android 返回键；iPhone 左边缘 0.01→0.38 / 220 ms 手势；设置页/键盘/录屏完成卡片/全屏仍优先），不再关闭投屏窗口。macOS 与 Windows 共用渲染层实现，协议仍 20。
- 产物：macOS `desktop/build/Phone-Media-0.1.41-arm64.dmg`，**157,239,435 B**，sha256 `d7fbb6a580bb108ad8dee01522eeac940039c8fcbf799055f57880fe425ad63f`（`hdiutil verify` VALID、dmg 内版本 0.1.41、`codesign --verify --deep --strict` 通过、`.pyc` 0）；Windows `desktop/artifacts/windows-build-20261211/installer-0.1.41/Phone Media Setup 0.1.41.exe`，**224,084,726 B**，sha256 `dc1856f1f3d14e67dde7a61e2b60a2a5444ab3fe8798e9996ab8079b5ef185c2`（NSIS 0.1.41.0，构建 278 秒，staging 779 MB，`.pyc` 0）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0141/`，服务器复算大小与 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；`publishedAt` windows/x64 **2026-12-12T04:14:24Z**、macos/arm64 **2026-12-12T04:14:31Z**；`publish verify` 两条 OK、`publish list` 两条 asset=ok。发布后删除服务器 tmp 副本。
- 线上验收：两平台 `currentVersion=0.1.40` 均返回 200、latestVersion 0.1.41 且 size/sha256 与产物一致，`Cache-Control: no-store`；`currentVersion=0.1.41` 均返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（Allow: GET）；两个 asset HEAD 200，Content-Length 224,084,726 / 157,239,435，Cache-Control immutable；完整下载后 size/sha256 与清单一致；下载后的 dmg 再次 verify、版本、codesign、`.pyc` 检查通过。
- 限制：未在 Windows 真机/VM 安装或运行 0.1.41，Windows 端边缘返回/Esc 无宿主验证；iPhone 的 Esc 返回手势未真机验证；未做客户端「检查更新/下载并安装」E2E。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0141-20261212/`（`report.md`、`results/api-windows.json`、`results/api-macos.json`、`results/headers-*.txt`、`results/publish-verify.txt`、`results/asset-downloads.txt`、`results/local-artifacts.txt`、`logs/release-notes.txt`）。

## 27. 2026-12-12 0.1.42 发布记录（已执行）

- 内容：ADB 冲突诊断与快速轮询。`app.py` 记录 adb 客户端/构建/server 版本、每次探测耗时/返回码/stderr 尾部、server-client 版本冲突；设备轮询先 `adb devices`，只对新设备补 `adb devices -l` 并缓存型号。sidecar 写 `adb tool`、`adb conflict`、`adb conflict cleared`、`adb probe error` 与设备行 `adb=probeMs=… rc=… client=… server=… conflict=…`，渲染层用脱敏诊断显示黄色 banner 和首次冲突 toast。`android_video.py` 在 `adb push` 失败时记录 class/winerror，执行 `adb kill-server`/`start-server` 后重试一次，仍失败给中文提示；`afc_backend.py` 在 Windows 空 iPhone 探测写日志时记录 `appleService=running|stopped|missing|unknown`。协议仍 20。
- 背景：用户 2026-12-12T06:31:52Z 的 Windows 0.1.41 日志显示，14:31 多次投屏都在 `capture stage=push` 后报 `OSError [WinError 590] {DebugActiveProcess 中的意外失败}`，`phase=android-push`、frames=0；同一手机媒体列表可读。iPhone 整段 `afc idevice_id empty rc=0 count=0`，无 Apple 的 WPD 设备，电脑端未枚举 iPhone。本次修复是日志分析 + 代码/单测 + 构建；未在用户 Windows 上复现故障，不能宣称真机修复确认。
- 验证：`npm run typecheck` rc=0；`npm run test:renderer` **318/318**；`desktop/tests` **761 OK (skipped=9)**；根 `tests` **215 OK (skipped=17)**；`git diff --check` 通过。macOS 0.1.42 已覆盖安装 `/Applications/Phone Media.app`，`codesign --verify --deep --strict` 通过、`.pyc` 0；包内 renderer `index-IZ2PxTDH.js`（sha256 `293bb0b7…`，426,080 B）/ `index-fENJQX6q.css`（`1da6e27f…`，76,546 B）、`main.js` `e646fb99…`；本机验证时无 Android/iPhone 在线，未跑真实投屏或冲突提示运行态。
- 产物：macOS `desktop/build/Phone-Media-0.1.42-arm64.dmg`，**157,149,162 B**，sha256 `5c8a99218b8fb2b23070a1f9863f691e20333dfb1c11a9d734d9d58791cfb604`（`hdiutil verify` VALID、dmg 内版本 0.1.42、codesign 通过、`.pyc` 0）；Windows `desktop/artifacts/windows-build-20261211/installer-0.1.42/Phone Media Setup 0.1.42.exe`，**224,115,946 B**，sha256 `b777989438d50930697855b1bf400dfa436d09ed345912b9fb813f637886348d`（NSIS 0.1.42.0，构建 247 秒，staging 779 MB、`.pyc` 0；staging Python/renderer 与仓库逐字节一致）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0142/`，服务器复算大小与 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；release notes 为 `logs/release-notes.txt`（268 B，无尾随换行）；`publishedAt` windows/x64 **2026-12-12T06:58:24Z**、macos/arm64 **2026-12-12T06:58:32Z**；`publish verify` 两条 OK、`publish list` 两条 asset=ok。发布后删除服务器 tmp 副本。
- 线上验收：两平台 `currentVersion=0.1.41` 均返回 200、latestVersion 0.1.42 且 size/sha256 与产物一致，`Cache-Control: no-store`；`currentVersion=0.1.42` 均返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（Allow: GET）；两个 asset HEAD 200，Content-Length 224,115,946 / 157,149,162，Cache-Control immutable；完整下载的 exe/dmg 与本地构建逐字节一致，下载 dmg 再次 `hdiutil verify`（VALID）、版本 0.1.42、codesign、`.pyc` 通过。
- 限制：WinError 590 与 ADB 版本冲突未在本机复现，Windows 安装器未在 Windows 真机安装/运行；真实 Android push 重启重试、冲突 banner/toast 未运行态验证；iPhone 未枚举原因（线/口/信任/驱动/Apple 服务/WPD）未确定；未做客户端「检查更新/下载并安装」E2E。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0142-20261212/`（`report.md`、`results/api-*.json`、`results/api-errors.txt`、`results/api-validation.txt`、`results/asset-heads.txt`、`results/asset-downloads.txt`、`results/download-verify.txt`、`results/local-artifacts.txt`、`results/server-verify.txt`、`results/publish-verify.txt`、`logs/release-notes.txt`、`logs/server-audit.txt`）。


## 28. 2026-12-12 0.1.43 发布记录（已执行）

- 内容：Android 投屏 ADB push 失败结构化排查日志。`desktop/python/android_video.py` 新增 `capture env`（os/release/version/python/adb 名称/adbBundled/creationflags/serverPort）；`_adb_push_server` 记录 attempt/remoteJar/server/serverBytes/timeout/port/state，OSError 记录 class/errno/winerror/strerror/adb（不写完整路径）；失败后探测 `adb version` 与系统通用子进程，重启 ADB 时记录 `recover begin/command/end` 的 rc/output/端口状态；第二次 push 失败再记录 attempt=2 与探测。日志仍脱敏设备 ID，走既有 mirror.log/诊断上传；协议仍 20。
- 验证：`npm run typecheck` rc=0；`npm run test:renderer` **318/318**；`desktop/tests` **763 OK (skipped=9)**；根 `tests` **215 OK (skipped=17)**；`git diff --check` 通过。macOS 0.1.43 已覆盖安装 `/Applications/Phone Media.app`，`android_video.py` `b7a4602f…`、`sidecar.py` `c171f6c9…`、`app.py` `e15c0773…`，`codesign --verify --deep --strict` 通过、`.pyc` 0；本机无 Android/iPhone 在线，未跑真实投屏或 590 复现。
- 产物：macOS `desktop/build/Phone-Media-0.1.43-arm64.dmg`，**157,100,377 B**，sha256 `180ba40c8e0b273f207ec8f5f9118a0b21ce4de7fd6752f2fd50ca7fadf4bf2f`（`hdiutil verify` VALID、dmg 内版本 0.1.43、codesign 通过、`.pyc` 0）；Windows `desktop/artifacts/windows-build-20261212/installer-0.1.43/Phone Media Setup 0.1.43.exe`，**224,108,233 B**，sha256 `b8fa0f9daaecd672bddfcbabb297b82eecf5e2e53b46f51a16eaff869750fbc1`（NSIS 0.1.43.0，构建 237 秒，staging 779 MB/797,560 KiB、`.pyc` 0；staging Python/renderer 与仓库逐字节一致）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0143/`，服务器复算大小与 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；release notes 为 `logs/release-notes.txt`（181 B）；`publishedAt` windows/x64 **2026-12-12T07:38:44Z**、macos/arm64 **2026-12-12T07:38:54Z**；`publish verify` 两条 OK、`publish list` 两条 asset=ok。发布后删除服务器 tmp 副本。
- 线上验收：两平台 `currentVersion=0.1.42` 均返回 200、latestVersion 0.1.43 且 size/sha256 与产物一致，`Cache-Control: no-store`；`currentVersion=0.1.43` 均返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（Allow: GET）；两个 asset HEAD 200，Content-Length 224,108,233 / 157,100,377，Cache-Control immutable；完整下载的 exe/dmg 与本地构建逐字节一致，下载 dmg 再次 `hdiutil verify`（VALID）、版本 0.1.43、codesign、`.pyc` 通过。
- 限制：本机无 Android/iPhone，WinError 590 未复现，Windows 安装器未在 Windows 真机安装/运行；新日志为静态单测 + 构建校验，实际字段需用户升级后上传诊断日志确认；未做客户端「检查更新/下载并安装」E2E。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0143-20261212/`（`report.md`、`results/api-*.json`、`results/headers-*.txt`、`results/api-errors.txt`、`results/api-validation.txt`、`results/asset-heads.txt`、`results/download-verify.txt`、`results/download-dmg-verify.txt`、`results/server-verify.txt`、`results/publish-windows.txt`、`results/publish-macos.txt`、`results/publish-verify.txt`、`logs/release-notes.txt`）。


## 29. 2026-12-13 0.1.45 发布记录（已执行）

- 内容：承接 0.1.44（Windows 过滤串口 `COM1`/非 Apple WPD、27015 未监听 0 ms 跳过 `idevice_id` 5 秒阻塞、Windows 原生 NSIS 打包脚本），新增 Windows 下 `adb push` 被系统安全策略拦截（`WinError 590`）时的自动兼容回退：同包 `adb version` 正常时跳过无效的 `adb kill-server` 重启并抛出 `AndroidPushBlockedError`，由 `MirrorManager.start()` 自动回退至零文件推送的只读 `screenrecord` MJPEG 通道与 ADB 控制（可设 `PMD_ANDROID_VIDEO_NO_FALLBACK=1` 关闭回退）。协议仍 20。
- 验证：根 `tests` **219 OK (skipped=17)**、`desktop/tests` **775 OK (skipped=13)**、`npm run typecheck` rc=0、`npm run test:renderer` **318/318**、`npm run test:mcp` **24/24**；Windows Python 3.12.13 原生执行 `test_android_video.py` **17/17 OK**。Windows 11 Build 26300 + 真实 Xiaomi 14 完成 0.1.45 原生打包、0.1.44→0.1.45 `/S` 静默升级（退出码 0，38 s）、`Phone Media.exe --self-check` **10/10 PASS**（`durationMs=13147`）以及安装版 `sidecar.py` 三档投屏（`native` `1200×2670` / `1080p` `486×1080` / `720p` `324×720`）、ADB 控制与 2.5 s MP4 录屏真机验收，结束后宿主与手机均 0 残留进程。
- 产物：Windows `Phone-Media-0.1.45-x64.exe`（Windows 原生构建 `Phone Media Setup 0.1.45.exe`），**224,088,106 B**，sha256 `d207a61db3d8df1456b08c194eef6849650f384681cf33c2df094abc4d8888cc`（NSIS 0.1.45.0，构建 342 s，staging 763.9 MiB，`.pyc` 0）；macOS `desktop/build/Phone-Media-0.1.45-arm64.dmg`，**157,086,965 B**，sha256 `1e88d96f9f184c025f49abca9c98644cd3049fa2cc1c938be0156c2b8df9de25`（`hdiutil verify` VALID、dmg 内版本 0.1.45、`codesign --verify --deep --strict` 通过、`.pyc` 0）。
- 上传与发布：`scp -P 32128` 到 `/Users/anduyin/charles_goods_data/tmp/pmd-0145/`，服务器复算大小与 SHA-256 与本地一致；Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；`publishedAt` windows/x64 **2026-12-13T14:10:36Z**、macos/arm64 **2026-12-13T14:10:37Z**；`publish verify` 两条 OK、`publish list` 两条 asset=ok。发布后删除服务器 tmp 副本。
- 线上验收：两平台 `currentVersion=0.1.44` 均返回 200、latestVersion 0.1.45 且 size/sha256 与产物一致，`Cache-Control: no-store`；`currentVersion=0.1.45` 均返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（Allow: GET）；两个 asset HEAD 200，Content-Length 224,088,106 / 157,086,965，`Cache-Control: public, max-age=31536000, immutable`；完整流式下载两个资产，精确字节数与 SHA-256 与清单逐字节一致。
- 限制：Windows 验收期间桌面锁屏，未在解锁桌面内人工点击独立投屏窗口；未做客户端「检查更新/下载并安装」E2E；macOS 本机安装版仍为 0.1.43（未覆盖 `/Applications/Phone Media.app`）。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。

## 30. 2026-12-14 0.1.46–0.1.48 发布记录（已执行）

- 内容：0.1.46/0.1.47 加入 Android 三级投屏（scrcpy H.264 → screenrecord H.264 → MJPEG）与常驻 adb shell 控制，修复 adbutils 推送失败后的回退链；0.1.48 补最后一步：Windows plain `AdbError`（非 `WinError 590`）时先 `adb kill-server/start-server` 并等待 3 秒，再抛给 `MirrorManager` 调用 `wait_for_android_adb_device()`，避免回退通道看不到已短暂消失的设备。协议仍 20。
- 验证：`npm run typecheck` rc=0；`npm run test:renderer` **319/319**；`npm run test:mcp` **24/24**；`desktop/tests` **805 OK (skipped=13)**（必须从仓库根运行）；根 `tests` **219 OK (skipped=17)**；`npm run build` 通过。macOS 0.1.48 已覆盖安装，`codesign --verify --deep --strict` 通过、`.pyc` 0；renderer `index-mpKD8kWa.js` **426.43 kB** sha256 `d5236d37df63f91b95be9b5769694f97d27d39a140c0168dc3ddd42faa4c2e7d`，CSS `index-fENJQX6q.css` **76.54 kB** sha256 `1da6e27f8d36d81643dc1013370783b582574ff85cebafb85756c9e9350de95e`，`main.js` sha256 `6a89ad3144372df2fab6e6acf156793adfd63948585175099c2cdcf9bf953497`，`python/android_video.py` sha256 `7d5c283503509ab4620111548cf45d122d4344681e6a93c59e2eca7c31808efe`（39,888 B）、`python/mirror.py` sha256 `2adc11a2d62bacf8b17020a3b67d2d32af1a3aef2cc89222a047de5b0511a555`、`python/sidecar.py` sha256 `a82941d3aea2655516b7f306a15f0dfbe2f790eecc0f5d1930b320e330901065`。
- Windows 真机（Windows 11 Build 26300，真实 Xiaomi 14 `d490e50d`）：0.1.48 安装器从线上直链下载后 SHA-256 与清单一致，`/S` 静默升级后 `package.json` 版本 0.1.48；安装版 GUI 主进程、renderer、GPU、network 与 sidecar 全部启动。harness `auto` 两轮均 **PASS**：scrcpy H.264 1200×2664、fps 60、control scrcpy、frames 6/15、`mirror.input` key home ok、stop ok；强制 `screenrecord-h264` **PASS**：1200×2670、fps 30、control adb、frames 2、input p50 97.3 ms、stop ok。真实推送失败触发回退的同一 `android_video.py` 预发布安装版测试 **PASS**：`recoverForFallback=1` → `fallback adb ready=1` → `backend fallback from=scrcpy-h264 to=screenrecord-h264 reason=adb_push_blocked`，frames 1、input p50 141 ms、stop ok。
- 产物：Windows `Phone Media Setup 0.1.48.exe` **224,364,174 B** sha256 `4d0c6e01a03d4702f0721b85573ee278d371f679257524d8ebf6a4a6b4923c50`（NSIS 0.1.48.0，Windows 原生构建 347 秒，staging 765.9 MiB、`.pyc` 0）；macOS `Phone-Media-0.1.48-arm64.dmg` **157,159,476 B** sha256 `ec939cba4e3063932d08ed429cb6342cd61cd9bf22ff272a7377de95abe48819`（`hdiutil verify` VALID、dmg 内版本 0.1.48）。前一版本 0.1.47 exe **224,392,561 B** sha256 `3ac20c12ade89412c14da61f8e11c07ce84f51aeb300fef91a7cce1b8108f339`，dmg **157,159,886 B** sha256 `ecf2dc452904bcd5012554aa75e427fafeaa3ec23d0a285e8587b48fefbd2371`。
- 上传与发布：上传到 `/Users/anduyin/charles_goods_data/tmp/pmd-0148/`，服务器复算大小与 SHA-256 与本地一致；使用 `/Users/anduyin/charles_goods_data/runtime/node/node publish.mjs`，Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；`publishedAt` 两平台均为 **2026-12-14T05:14:31Z**；`publish verify` 两条 OK、`publish list` 两条 asset=ok。发布后删除服务器 tmp 副本。
- 线上验收：两平台 `currentVersion=0.1.47` 均返回 200、latestVersion 0.1.48 且 size/sha256 与产物一致；`currentVersion=0.1.48` 均返回 200 且 `asset=null`；`platform=linux` 400、`macos&arch=x64` 404、POST 405；两个 asset HEAD 200，Content-Length 224,364,174 / 157,159,476，`Cache-Control: public, max-age=31536000, immutable`；macOS 资产完整下载后大小与 SHA-256 与清单逐字节一致；Windows 安装器已由目标机从线上完整下载并复算一致。
- 限制：0.1.48 安装版两轮 `auto` 测试的 adbutils 推送都成功，因此包内回退分支没有被再次自然触发；回退证据来自同一份 `android_video.py` 的预发布安装版（Windows 上仅该文件被替换，测试后已打包并覆盖安装 0.1.48）。未重复 Windows 全新 VM 安装/卸载测试；未验证 iPhone；更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/windows-0148-20261214/`（`harness.py`、`logs/auto-0148.log`、`auto-0148b.log`、`tier2-0148.log`、`results-0148/`、`results-0148b/`、`results-0148-tier2/`、`results-0147/harness-auto-fallback.json`）。

## 31. 2026-12-14 0.1.49 发布记录（已执行）

- 内容：修复 Windows Android 投屏 `adbutils.sync.push` 偶发空文本 `AdbError`：推送改用默认 `check=False`，空 `AdbError` 时重启 adb server、轮询 `adb -s <serial> get-state` 至 `device`（最多 8 秒）后真实重试一次；成功继续 scrcpy H.264，失败才回退 screenrecord。`WinError 590` 保持快速回退，offline/unauthorized 不重试。协议仍 20。
- 验证：`npm run typecheck` rc=0；`npm run test:renderer` **319/319**；`npm run test:mcp` **24/24**；`desktop/tests` **820 OK (skipped=12)**（必须从仓库根运行）；根 `tests` **219 OK (skipped=17)**；`npm run build` 通过。macOS 0.1.49 已覆盖安装，`codesign --verify --deep --strict` 通过、`.pyc` 0；renderer `index-mpKD8kWa.js` **426.43 kB** sha256 `d5236d37df63f91b95be9b5769694f97d27d39a140c0168dc3ddd42faa4c2e7d`，CSS `index-fENJQX6q.css` **76.54 kB** sha256 `1da6e27f8d36d81643dc1013370783b582574ff85cebafb85756c9e9350de95e`，`main.js` sha256 `6a89ad3144372df2fab6e6acf156793adfd63948585175099c2cdcf9bf953497`，`python/android_video.py` sha256 `e43ca2fc9dbb3e5313194115b261a77a3246088f57860777e5eec2db1d365f14`（41,386 B）、`python/mirror.py` sha256 `2adc11a2d62bacf8b17020a3b67d2d32af1a3aef2cc89222a047de5b0511a555`、`python/sidecar.py` sha256 `a82941d3aea2655516b7f306a15f0dfbe2f790eecc0f5d1930b320e330901065`。
- 产物：Windows `Phone Media Setup 0.1.49.exe` **224,321,029 B** sha256 `86f95baca3e24d80c1fc975838351549a27bcca18e1dc1c49f1b31adff8c82b6`（NSIS 0.1.49.0，Windows 原生构建 349 秒，staging 765.9 MiB、`.pyc` 0、adbutils 2.12.0 自检通过）；macOS `Phone-Media-0.1.49-arm64.dmg` **157,191,531 B** sha256 `9daf10adebeb14feb14eba4b02c8d572d071fdd5484e102d0bfc05c25e945e83`（`hdiutil verify` VALID、dmg 内版本 0.1.49）。
- 上传与发布：上传到 `/Users/anduyin/charles_goods_data/tmp/pmd-0149/`，服务器复算大小与 SHA-256 与本地一致；使用 `/Users/anduyin/charles_goods_data/runtime/node/node publish.mjs`，Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；`publishedAt` 两平台均为 **2026-12-14T06:38:34Z**；`publish verify` 两条 OK。发布后删除服务器 tmp 副本。
- Windows 真机（Windows 11 Build 26300，真实 Xiaomi 14 `d490e50d`）：从线上直链完整下载 224,321,029 B 后 SHA-256 与清单一致；`/S` 静默安装 38.7 秒后 `package.json`=0.1.49；安装版 GUI 启动 4 个 Electron 进程 + 1 个 sidecar，关闭后 0 残留。harness `auto` **2/2 PASS**：第 1 轮 start 754.8 ms、1200×2664、transport=h264/control=scrcpy、frames 6→48、input p50 0.2 ms、stop ok；第 2 轮 start 785.8 ms、frames 6→20、input p50 0.3 ms、stop ok；每轮 adbutils push 成功 90,980 B。首轮因手机 `Dozing`/锁屏出现 `frames=0`，唤醒并解锁后重跑通过，不是产品缺陷。
- 线上验收：两平台 `currentVersion=0.1.48` 均返回 200、latestVersion 0.1.49 且 size/sha256 与产物一致；`currentVersion=0.1.49` 均返回 200 且 `asset=null`；`platform=linux` 400、`macos&arch=x64` 404、POST 405；两个 asset HEAD 200，Content-Length 224,321,029 / 157,191,531，`Cache-Control: public, max-age=31536000, immutable`；macOS 资产完整下载后大小与 SHA-256 与清单逐字节一致且 `hdiutil verify` VALID；Windows 安装器已由目标机从线上完整下载并复算一致。
- 限制：原始自然空 `AdbError` 未稳定复现（安装版两轮 `auto` 均推送成功，重试分支仅由注入失败验证）；未重复 Windows 全新 VM 安装/卸载测试；未验证 iPhone；更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0149-20261214/`（online/verify.log、run-1.json、run-1.log、run-2.json、run-2.log、run-0-screen-asleep.json、android-state-before-wake.png、report.md）。

## 32. 2026-12-16 0.1.50 发布记录（已执行）

- 内容：新增顶栏二维码解析小工具（从剪贴板图片离线识别、复制文本或经用户确认后用默认浏览器打开链接）；Windows 增加 iPhone 截图筛选、WPD 投屏设备识别与控制状态提示；Windows 安装器集成默认不勾选的 iPhone USB 替代驱动栈可选实验组件（`/EnableIosUsbStack`，需管理员），并完成深度 CR 加固（静默安装/卸载退出码传播、无手机/端口冲突早退、卸载 fail-closed 与恢复入口、ProgramData 目录/ACL 检查；未修 P1-1：UAC 前脚本位于用户可写安装目录）；清理审计 H1–H4 旧冗余代码（fc06adf，净删约 1,014 行）。sidecar 协议 21；Windows 安装器未签名，macOS 仅 ad-hoc 签名。
- 发布前验证：`npm run typecheck` rc=0、`npm run test:renderer` **330/330**、`npm run test:mcp` **24/24**、`desktop/tests` **Ran 816 tests，OK (skipped=12)**、根 `tests` **Ran 229 tests，OK (skipped=17)**、`npm run build` 成功。QR 小工具发布前 Electron 冒烟 18/18、真实 Chrome 打开默认浏览器 6/6；macOS 发布构建安装后首个干净实例正常启动，连接真实 iPhone（`00008150-000648420EC0401C`）读取 100 项媒体。Windows 发布安装器在本机交叉构建并校验 staging 与当前源码逐文件一致、`.pyc` 0；Windows 实现沿用 CR 修复后的脚本（同一 install/uninstall 哈希），CR 后只做过 Windows 无手机实测，未在发布构建上重新用真实 iPhone 安装/绑定/投屏复测。
- 产物：macOS `desktop/build/Phone-Media-0.1.50-arm64.dmg`，**157,234,628 B**，sha256 `43938d9508c839a54b70f41af9487ffedc222a8a9c72302749033cb6ce76e304`（`hdiutil verify` VALID、dmg 内版本 0.1.50、`codesign --verify --deep --strict` 通过、`.pyc` 0）；Windows `desktop/artifacts/windows-release-0150-20261216/Phone Media Setup 0.1.50.exe`，**229,199,802 B**，sha256 `852fac3dee3d453ffc4c5587f8c7a33e6700ec0058598175ee6f211f488e1618`（NSIS 0.1.50.0，构建 285 秒，staging 790M/809,356 KiB、`.pyc` 0；staging 的 renderer/main/mirror.py/sidecar.py/app.py 与仓库逐字节一致，install/uninstall 脚本 sha256 `d8059e35…` / `d3b1c433…`）。
- 上传与发布：上传到服务器 `/Users/anduyin/charles_goods_data/tmp/pmd-0150/`，服务器复算大小与 SHA-256 与本地一致；使用 `/Users/anduyin/charles_goods_data/runtime/node/node publish.mjs`，Windows 优先、macOS 其次，`--operator hanshousang`，`--root /Users/anduyin/charles_goods_data/app/update-service-data`；release notes 为 360 B（sha256 `43fb8858778638412af7764cc96ec1a19280b45f0f5dc365d54c9739309bbb62`）；`publishedAt` windows/x64 **2026-12-16T06:27:50Z**、macos/arm64 **2026-12-16T06:27:59Z**；`publish verify` 两平台 OK、`publish list` asset=ok。发布后删除服务器 tmp 副本。
- 线上验收：两平台 `currentVersion=0.1.49` 均返回 200、latestVersion 0.1.50，asset 的 platform/arch/kind/size/sha256/url/releaseNotes/publishedAt 与本地一致，`Cache-Control: no-store`；`currentVersion=0.1.50` 均返回 200 且 `asset=null`；`platform=linux` 400、`macos&arch=x64` 404、POST 405（`Allow: GET`）；两个 asset HEAD 200，Content-Length 229,199,802 / 157,234,628，`Cache-Control: public, max-age=31536000, immutable`；两平台完整下载后大小与 SHA-256 与清单一致（约 205 秒），下载的 dmg 再次 `hdiutil verify` VALID、版本 0.1.50、codesign 通过、`.pyc` 0。
- 限制：Windows 发布构建未在 Windows 真机安装/运行（final3 真机证据属于 CR 前构建，CR 修复版只做过无手机实测；CR 后未再真机复测）；P1-1 风险仍在；QR 小工具 Windows 真机 UI 未手验；未做客户端「检查更新/下载并安装」E2E。更新通道仍为明文 HTTP、清单未独立签名；Windows 安装器未签名、macOS 仅 ad-hoc 签名。
- 证据：`desktop/artifacts/manual-test/publish-0150-20261216/`（`report.md`、`results/api-*.json`、`headers-*.txt`、`api-errors.txt`、`api-validation.txt`、`asset-heads.txt`、`download-verify.txt`、`local-artifacts.txt`、`server-verify.txt`、`server-audit.txt`、`publish-windows.txt`、`publish-macos.txt`、`publish-verify.txt`、`macos-artifact.txt`、`windows-artifact.txt`、`logs/`、`installer/`、`macos/`、`upload/`）。

## 33. 2026-12-17 0.1.52 发布记录（已执行）

- 内容：Android 12+ 常驻 MediaHelper 与 sidecar 预览编码缓存（真实 Xiaomi 14 验证，整体未达 100×，数据见 `desktop/artifacts/perf-100x-20261216/report.md`）；项目与安装包瘦身（项目目录约 12G→4.1G，Windows staging 809,416→577,536 KiB、Windows 安装器 229,220,071→176,911,445 B，macOS DMG 157,326,098→133,995,702 B）；桌面端版本 0.1.50→0.1.52，sidecar 协议仍为 21。
- 发布前验证：`npm run typecheck` rc=0、`npm run test:renderer` **330/330**、`npm run test:mcp` **24/24**、根 `tests` **251 OK (skipped=17)**、`desktop/tests` **829 项（Ran 816 tests，OK (skipped=13)）**、`npm run build` 成功；构建校验见 `desktop/artifacts/release-0152-20261217/report.md`。共享 Windows runtime/toolchains/coredevice 资产与 Tk 便携包未改；精简后的 Windows 桌面包未在 Windows 真机运行验证，0.1.52 未覆盖本机 `/Applications/Phone Media.app`（0.1.50 本地性能优化构建）也未单独启动。
- 产物：macOS `desktop/build/Phone-Media-0.1.52-arm64.dmg`，**133,995,702 B**，sha256 `ec2a004602257c14a681aedaed769360e5363c3aed8cba075f710ccfc38bced4`（UDBZ；`hdiutil verify` VALID、dmg 内版本 0.1.52、`codesign --verify --deep --strict` 通过、`.pyc` 0）；Windows `desktop/artifacts/windows-release-0152-20261217/Phone Media Setup 0.1.52.exe`，**176,911,445 B**，sha256 `f72dadccd05b96c924c51a715c3325c3d267f74b8dfdba02904a61dde04c259c`（NSIS 0.1.52.0，构建 195 秒，staging 564M/577,536 KiB、`.pyc` 0，adbutils 2.12.0 / Apple USB / iPhone USB 替代栈 / HDC 校验通过）。
- 上传与发布：上传到服务器 `/Users/anduyin/charles_goods_data/tmp/pmd-0152/`，服务器复算大小与 SHA-256 与本地一致；release notes 为 485 B（sha256 `aecc4d3402ef361546d20eaa422a5039fbdc62dacff1b8826630ab424a946d16`）；使用 `/Users/anduyin/charles_goods_data/runtime/node/node publish.mjs`，Windows 优先、macOS 其次，`--operator hanshousang`、`--root /Users/anduyin/charles_goods_data/app/update-service-data`、`--notes-file /Users/anduyin/charles_goods_data/tmp/pmd-0152/release-notes.txt`；`publishedAt` windows/x64 **2026-12-17T13:21:12Z**、macos/arm64 **2026-12-17T13:21:35Z**；`publish verify` 两平台 OK、`publish list` 两条 asset=ok，audit 已追加；发布后删除服务器 tmp/ 副本（目录已移除）。
- 线上验收：两平台 `currentVersion=0.1.50` 均返回 200，`Content-Type: application/json; charset=utf-8`、`Cache-Control: no-store`、`schema=1`、`channel=stable`、`latestVersion=0.1.52`，asset 的 platform/arch/kind/size/sha256/url/releaseNotes/publishedAt 与本地一致；`currentVersion=0.1.52` 均返回 200 且 `asset=null`；`platform=linux` 400、`platform=macos&arch=x64` 404、POST 405（`Allow: GET`）；两个 asset HEAD 200，Content-Length 176,911,445 / 133,995,702，`Cache-Control: public, max-age=31536000, immutable`；两平台完整下载（约 238 秒）后大小与 SHA-256 与清单一致，exe `MZ` 头正常，dmg 再次 `hdiutil verify` VALID、版本 0.1.52、codesign 通过、`.pyc` 0、dmg 内 `app.py`/`sidecar.py`/helper JAR 哈希与仓库一致；临时下载已清理。
- 限制：Windows 发布安装包未在 Windows 真机安装/运行（final3 真机证据属于 0.1.50 CR 前构建）；Windows 安装器沿用含未修 P1-1 的 iPhone USB 替代栈脚本（UAC 前脚本位于用户可写安装目录），仅限受信任用户和受控环境；macOS 仅 ad-hoc 签名，Windows 安装器未签名，更新通道为明文 HTTP、清单未独立签名；未做客户端「检查更新/下载并安装」E2E。
- 证据：`desktop/artifacts/manual-test/publish-0152-20261217/`（`results/` 下 API/HEAD/下载验收、publish/verify/list 输出、audit、清理记录，`report.md`）。

## 34. 2026-12-26 0.1.53 发布记录（已执行）

- 内容：基于提交 `6f20a8f` 发布，sidecar 协议保持 **21**。汇总 0.1.52 之后的全部改动：Windows 端 Android 文件推送与单 APK 安装默认改用纯标准库原生 ADB Shell V2（`adb_shell_v2.py`，3 轮独立 CR + 短超时修复，可用 `PMD_ANDROID_SHELL_V2=1/0` 覆盖，绕过 `sync SEND`）；Windows 安装器默认提供 netmuxd 0.4.4 + libusb0 iPhone USB 驱动选项与固定哈希校验、设置页只读「检查 iPhone 驱动」；Android/iPhone 未投屏主窗口 `F3` 截屏与 `Cmd/Ctrl+V` 粘贴、可选 Android 截图存入相册（默认关闭）；投屏窗口右侧内嵌 420px 自动化脚本面板、预设目录下拉、「下一步」单步控制与多语言历史浏览脚本、OCR 搜索控制-only 剪贴板粘贴并移除预热；Android 原生画质编码器失败自动降级 1080p、iPhone 缺失开发者镜像恢复条、Monitor 默认请求线上 Web 同域、投屏剪贴板自动同步与放大拖动修复。
- 发布前验证：离线 `npm run typecheck` rc=0、`npm run build` 通过、`npm run test:renderer` **406/406**、`npm run test:mcp` **24/24**、根 `tests` **350 OK (skipped=17)**、`desktop/tests` **896 OK (skipped=12)**。Windows 11 + 华为 P30 Pro（`VOG-AL00`，Android 10 / SDK 29）深度实测：Shell V2 0 B～16 MiB（10 档，16 MiB 647.2 ms / **24.72 MiB/s**）全部 `mode=644` 与 SHA-256 校验通过、特殊/UTF-8 路径无注入、只读 `/system` 与不存在序列号错误分类正确；`AndroidVideoSession` 连续 6 轮（`1080p`/`720p`/`native`/`1080p`/`1080p`/`native+audio`）全部 `transport=shell_v2`、`transport=h264`、`ctrl_ok=True`、清理零残留；`AndroidClipboardWatch` 3 轮均 `active=True`、`transport=shell_v2`；`sidecar.py` 端到端截图存入相册入库确认并清理（590.8 ms）；`AndroidMediaProvider.install_apk` 无效 ZIP 流式探针（207.8 ms）精确返回 `INSTALL_PARSE_FAILED_UNEXPECTED_EXCEPTION`、并发守卫生效、128 MiB 取消耗时 `0.8 ms`。发布前安装包真机验收：macOS `0.1.53`（`desktop/build/Phone Media.app`，隔离实例）连接真实 iPhone 返回协议 21 与 100 项媒体；Windows `0.1.53`（目标机 `ZHAOYECHUAN`）静默 `/S` 从 0.1.50 升级（exit 0，30.6 s，保留 `127.0.0.1:27015` 监听），7 个安装文件 SHA-256 与仓库一致，安装版 `sidecar.py` 走 `shell_v2` 完成 1080p H.264 投屏（1,251.8 ms）与剪贴板通道（603.6 ms），`Phone Media.exe --self-check` **10/10 PASS**（4,276 ms）。
- 产物：Windows `desktop/artifacts/windows-release-0153-20261226/Phone Media Setup 0.1.53.exe`，**178,661,368 B**，sha256 `e0e17767c915c3c53aa781d8436cd35555e06a994d3db78c589a0eaf466fde23`（staging 570M/584,168 KiB，构建 179 s，`.pyc` 0，`ADBUTILS_VERIFY_OK adbutils=2.12.0`，4 二进制 netmuxd USB 栈校验通过，7 关键文件哈希一致）；macOS `desktop/build/Phone-Media-0.1.53-arm64.dmg`，**134,138,564 B**，sha256 `4be2849dc6c4402522950de3b38b30a09ca95ebea7da493720b768238f5416ec`（`hdiutil verify` VALID、版本 `0.1.53`、`codesign --verify --deep --strict` 通过、`.pyc` 0、7 关键文件哈希一致）。
- 上传与发布：`scp -P 32128` 上传至 `/Users/anduyin/charles_goods_data/tmp/pmd-0153/`，服务器复算大小与 SHA-256 一致；`release-notes.txt` 1,265 B（sha256 `824b08641fc34a79fa917c6fd840d3a0fae0b978b751603817c46f65dbee1dbf`）；使用 `/Users/anduyin/charles_goods_data/runtime/node/node publish.mjs`，先 Windows 后 macOS，`--operator hanshousang`、`--root /Users/anduyin/charles_goods_data/app/update-service-data`、`--notes-file .../release-notes.txt`；`publishedAt` windows/x64 **2026-12-26T10:18:27Z**、macos/arm64 **2026-12-26T10:18:28Z**；`publish verify` 两条 OK、`publish list` 两条 `asset=ok`，audit 已追加两条 publish 记录；服务器临时目录已清理。
- 线上验收：两平台 `currentVersion=0.1.52` 均返回 200、`application/json; charset=utf-8`、`Cache-Control: no-store`、`schema=1`、`channel=stable`、`latestVersion=0.1.53`，`asset` 与 `releaseNotes` 完全一致；两平台 `currentVersion=0.1.53` 均返回 200 且 `asset=null`；错误路径 `platform=linux` 400、`macos&arch=x64` 404、`POST` 405（`Allow: GET`）；两个 asset `HEAD` 200，精确 `Content-Length`、`Cache-Control: public, max-age=31536000, immutable`；两平台完整下载（总计 179.3 s）大小与 SHA-256 与清单一致，Windows `.exe` 具备 `MZ` 头，macOS `.dmg` `hdiutil verify` VALID、版本 `0.1.53`、`codesign --verify --deep --strict` 通过、`.pyc` 0、关键文件与仓库一致；临时下载已清理。
- 限制：未安装真实可安装 APK 验证 `Success` 终态；未在 Windows 目标机接入真实 iPhone 复测最终 `0.1.53` 安装版的媒体、投屏、带手机驱动绑定与 `netmuxd`；未在 Windows 测试 Xiaomi 14 或其他 ROM；未覆盖本机 `/Applications/Phone Media.app`；未做客户端「检查更新/下载并安装」E2E；macOS 仅 ad-hoc 签名，Windows 安装器未签名，更新通道仍为内网明文 HTTP、清单未独立签名。
- 证据：`desktop/artifacts/manual-test/publish-0153-20261226/`（`report.md`、`logs/makensis-windows-0153.log`、`results/publish-output.txt`、`results/online-verify.txt`、`results/api-*-0152.json`、`upload/release-notes.txt`）。

<a id="release-0-1-54"></a>

## 35. 2026-12-27 0.1.54 发布记录（已执行）

本次在 `6c988eb` 上升级版本号，发布提交为 `f89804e`，协议保持 21。用户可在「设置 → 快捷键 → 截屏到剪贴板」录入功能键或组合键、停用或恢复 F3。两窗口同步设置，停用快捷键仍可点击投屏工具栏截屏。

| 下载 | 发布时间（UTC） | 字节 | SHA-256 |
|---|---|---:|---|
| [Windows x64](http://hanshousang-hss.test.net/phone-media/windows/x64/0.1.54/Phone-Media-0.1.54-x64.exe) | 2026-12-27T02:57:27Z | 178,659,488 | `1280a9c81122c6660d7ae34be77e221b2eba9ec9da9b84364c318129556d3382` |
| [macOS arm64](http://hanshousang-hss.test.net/phone-media/macos/arm64/0.1.54/Phone-Media-0.1.54-arm64.dmg) | 2026-12-27T02:57:28Z | 134,123,410 | `58dae55406b5c3792035e68f173cc6e2d545d9bd17987aeb6990743accac81c2` |

- **构建与回归**。类型检查和构建通过。渲染层 410/410、MCP 24/24、更新服务 6/6。桌面 Python 共 883 项，跳过 13 项。根目录 Python 共 350 项，跳过 17 项。其余均通过。macOS 正式包的快捷键界面检查 51/51 通过。
- **安装包**。Windows NSIS 解包后，构建目录中的 4,812 个文件逐一比对一致，另有安装器插件和卸载程序。macOS DMG 校验通过，应用版本、ad-hoc 签名和 2,851 个文件及符号链接均复核通过。两平台均确认新快捷键代码、33 个编译文件和 7 个关键组件与构建输入一致，无 Python 字节码缓存。
- **线上发布**。两包和 532 字节更新说明在服务器复算 SHA-256 后，执行 `publish.mjs publish`，先 Windows 再 macOS。两次发布均已写入审计。清理本次临时上传目录后再次执行 `verify` 和 `list`，两平台均通过。
- **线上验收**。0.1.52 和 0.1.53 均收到相同的 0.1.54 清单，0.1.54 返回 `asset=null`。两平台 HEAD 的长度与缓存头正确，完整下载的字节数与 SHA-256 均与本地一致。线上 EXE 通过 NSIS 解压测试，线上 DMG 通过完整性、挂载、版本、签名与逐文件检查。Linux、macOS x64 和 POST 分别返回 400、404 和 405。
- **客户端**。隔离的 macOS 0.1.52、0.1.53 在「软件更新」中显示新版本、完整更新说明及「下载并安装」。0.1.54 显示已是最新，共用旧版测试配置时保留相册开关并默认使用 F3。
- **范围**。未覆盖本机安装版，未执行客户端自动覆盖安装。Windows 未实机安装，本次手机截屏未真机验证。macOS 仅作 ad-hoc 签名，Windows 安装器未签名。更新服务沿用内网 HTTP，清单没有独立签名。
- **证据**。本机 `desktop/artifacts/manual-test/publish-0154-20261227/report.md` 及同目录的 `results/`、`logs/`。

// Phone Media：iPhone USB 投屏采集辅助进程（macOS）。
//
// iPhone 的屏幕在 CoreMediaIO 里是一个 muxed 的 external 采集设备，只有在进程内
// 打开 kCMIOHardwarePropertyAllowScreenCaptureDevices 后才会被 AVFoundation 枚举。
// ffmpeg 的 avfoundation 输入只枚举 video 设备，拿不到它，所以用这个原生小工具：
//   --list                 输出 JSON 设备列表后退出
//   --device-name <name>   在同一进程内唯一选中屏幕、绑定 uniqueID 并持续采集
// 参数：--max-height <px>（可选）、--fps <n>（默认 30）、--jpeg-quality <0..1>（默认 0.72）。
// stderr 只输出不含设备名的状态；stdout 只写 JPEG 字节，由 sidecar 的
// extract_jpeg_frames 分帧。
import Foundation
import AVFoundation
import CoreMediaIO
import CoreImage
import CoreGraphics

let listOnly = CommandLine.arguments.contains("--list")

func argumentValue(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let index = args.firstIndex(of: name), index + 1 < args.count else { return nil }
    return args[index + 1]
}

func enableScreenCaptureDevices() -> OSStatus {
    var address = CMIOObjectPropertyAddress(
        mSelector: CMIOObjectPropertySelector(kCMIOHardwarePropertyAllowScreenCaptureDevices),
        mScope: CMIOObjectPropertyScope(kCMIOObjectPropertyScopeGlobal),
        mElement: CMIOObjectPropertyElement(kCMIOObjectPropertyElementMain)
    )
    var allow: UInt32 = 1
    return CMIOObjectSetPropertyData(
        CMIOObjectID(kCMIOObjectSystemObject),
        &address,
        0,
        nil,
        UInt32(MemoryLayout<UInt32>.size),
        &allow
    )
}

func iosScreenDevices() -> [AVCaptureDevice] {
    // USB 屏幕来自 CMIO 的 muxed 通道。仅创建 external DiscoverySession
    // 在 macOS 27 上不会启动该通道的发现；显式枚举 muxed 后才会收到设备。
    // 保留 modern 枚举并按 uniqueID 去重，避免同一屏幕出现两次。
    var discovered = AVCaptureDevice.devices(for: .muxed)
    if #available(macOS 14.0, *) {
        let session = AVCaptureDevice.DiscoverySession(
            deviceTypes: [.external],
            mediaType: .muxed,
            position: .unspecified
        )
        discovered.append(contentsOf: session.devices)
    }
    // modelID 是 "iOS Device" 才来自 iOS Screen Capture；muxed 已排除相机。
    var seen = Set<String>()
    return discovered.filter {
        $0.modelID == "iOS Device" && $0.hasMediaType(.muxed)
            && $0.isConnected && seen.insert($0.uniqueID).inserted
    }
}

func waitForDevices(timeout: TimeInterval = 4.0) -> [AVCaptureDevice] {
    let deadline = Date().addingTimeInterval(timeout)
    repeat {
        let devices = iosScreenDevices()
        if !devices.isEmpty { return devices }
        // CMIO 通过主 RunLoop 交付设备连接通知。sleep 会让这段等待一直
        // 看不到已连接的屏幕；必须处理事件，而不是只延长超时时间。
        RunLoop.current.run(until: Date().addingTimeInterval(0.15))
    } while Date() < deadline
    return []
}

func emitList(_ devices: [AVCaptureDevice]) {
    let payload: [[String: Any]] = devices.map { device in
        [
            "name": device.localizedName,
            "uniqueId": device.uniqueID,
            "model": device.modelID,
            "connected": device.isConnected,
        ]
    }
    do {
        let data = try JSONSerialization.data(withJSONObject: payload, options: [])
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data([0x0A]))
    } catch {
        FileHandle.standardError.write(Data("无法输出设备列表。\n".utf8))
        exit(1)
    }
}

func fail(_ message: String, code: Int32 = 1) -> Never {
    FileHandle.standardError.write(Data(("[ios-capture] " + message + "\n").utf8))
    exit(code)
}

func ensureCameraAccess() {
    switch AVCaptureDevice.authorizationStatus(for: .video) {
    case .authorized:
        return
    case .denied, .restricted:
        fail("没有相机/屏幕采集权限。请在 Mac 系统设置 → 隐私与安全性 → 摄像头中允许 Phone Media，然后重试。", code: 10)
    case .notDetermined:
        FileHandle.standardError.write(Data("[ios-capture] requesting permission\n".utf8))
        let semaphore = DispatchSemaphore(value: 0)
        var granted = false
        AVCaptureDevice.requestAccess(for: .video) { allowed in
            granted = allowed
            semaphore.signal()
        }
        if semaphore.wait(timeout: .now() + 60) == .timedOut {
            fail("等待 Mac 摄像头授权超时，请允许权限后重试。", code: 11)
        }
        if !granted {
            fail("相机/屏幕采集权限被拒绝，请在 Mac 系统设置中允许 Phone Media 后重试。", code: 10)
        }
    @unknown default:
        fail("无法确认相机/屏幕采集权限。")
    }
}

let status = enableScreenCaptureDevices()
if status != noErr {
    fail("无法开启屏幕采集设备（status=\(status)）。")
}

// 屏幕采集通道在 CoreMediaIO 里仍属于 muxed 采集设备：未授权相机时
// AVCaptureDevice 不会把它枚举出来。必须先请求授权，再发现设备。
ensureCameraAccess()

if listOnly {
    emitList(waitForDevices())
    exit(0)
}

guard let deviceName = argumentValue("--device-name"), !deviceName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
    fail("缺少 --device-name 参数。", code: 2)
}

func deviceNameKey(_ name: String) -> String {
    name.precomposedStringWithCanonicalMapping
        .replacingOccurrences(of: "’", with: "'")
        .replacingOccurrences(of: "‘", with: "'")
        .split(whereSeparator: { $0.isWhitespace }).joined(separator: " ").lowercased()
}

func waitForTargetDevice(name: String, timeout: TimeInterval = 8.0) -> AVCaptureDevice {
    let wanted = deviceNameKey(name)
    let deadline = Date().addingTimeInterval(timeout)
    repeat {
        let matches = iosScreenDevices().filter { deviceNameKey($0.localizedName) == wanted }
        if matches.count > 1 {
            fail("检测到同名的多台 iPhone，无法唯一确认投屏目标。请断开其他同名设备后重试。")
        }
        if let selected = matches.first { return selected }
        RunLoop.current.run(until: Date().addingTimeInterval(0.15))
    } while Date() < deadline
    fail("没有找到所选 iPhone 的 USB 屏幕通道。请保持手机解锁且屏幕点亮，确认已信任此电脑后重试。")
}

// CMIO 屏幕发现进程退出后，通道会被释放；不能把一次 --list 的结果
// 交给第二个进程重新打开。选择、uniqueID 绑定和采集必须由同一个进程拥有。
let device = waitForTargetDevice(name: deviceName)
let uniqueID = device.uniqueID

let maxHeight = Int(argumentValue("--max-height") ?? "") ?? 0
let targetFPS = max(1.0, Double(argumentValue("--fps") ?? "") ?? 30.0)
let jpegQuality = min(1.0, max(0.2, Double(argumentValue("--jpeg-quality") ?? "") ?? 0.72))

final class FrameWriter: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, @unchecked Sendable {
    private let session = AVCaptureSession()
    private let output = AVCaptureVideoDataOutput()
    private let context = CIContext(options: [.useSoftwareRenderer: false])
    private let writeLock = NSLock()
    private let colorSpace = CGColorSpaceCreateDeviceRGB()
    private let maxHeight: Int
    private let interval: Double
    private let quality: Double
    private var lastEmit: Double = 0
    private var stopped = false

    init(maxHeight: Int, targetFPS: Double, quality: Double) {
        self.maxHeight = maxHeight
        self.interval = 1.0 / targetFPS
        self.quality = quality
    }

    func start(device: AVCaptureDevice) {
        do {
            let input = try AVCaptureDeviceInput(device: device)
            session.beginConfiguration()
            guard session.canAddInput(input) else {
                fail("无法添加投屏输入。")
            }
            session.addInput(input)

            output.videoSettings = [
                kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA
            ]
            output.alwaysDiscardsLateVideoFrames = true
            output.setSampleBufferDelegate(self, queue: DispatchQueue(label: "pmd.ios.frames"))
            guard session.canAddOutput(output) else {
                fail("无法添加投屏输出。")
            }
            session.addOutput(output)
            if let connection = output.connection(with: .video) {
                if connection.isVideoRotationAngleSupported(0) {
                    connection.videoRotationAngle = 0
                }
                if connection.isVideoMirroringSupported {
                    connection.isVideoMirrored = false
                }
            }
            session.commitConfiguration()
            session.startRunning()
            if !session.isRunning {
                fail("投屏采集未能启动，请确认已允许相机/屏幕采集权限后重试。")
            }
            FileHandle.standardError.write(Data("[ios-capture] started\n".utf8))
        } catch {
            fail("无法启动投屏采集：\(error.localizedDescription)")
        }
    }

    func sessionObject() -> AVCaptureSession {
        return session
    }

    func stop() {
        guard !stopped else { return }
        stopped = true
        if session.isRunning {
            session.stopRunning()
        }
    }

    func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        if stopped { return }
        let now = CACurrentMediaTime()
        if lastEmit > 0 && now - lastEmit < interval {
            return
        }
        lastEmit = now
        guard let buffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        var image = CIImage(cvPixelBuffer: buffer)
        if maxHeight > 0 && image.extent.height > CGFloat(maxHeight) {
            let scale = CGFloat(maxHeight) / image.extent.height
            image = image.transformed(by: CGAffineTransform(scaleX: scale, y: scale))
        }
        let options: [CIImageRepresentationOption: Any] = [
            CIImageRepresentationOption(rawValue: kCGImageDestinationLossyCompressionQuality as String): quality
        ]
        guard let jpeg = context.jpegRepresentation(
            of: image,
            colorSpace: colorSpace,
            options: options
        ) else {
            return
        }
        writeLock.lock()
        defer { writeLock.unlock() }
        do {
            try FileHandle.standardOutput.write(contentsOf: jpeg)
        } catch {
            stop()
        }
    }
}

let writer = FrameWriter(maxHeight: maxHeight, targetFPS: targetFPS, quality: jpegQuality)
writer.start(device: device)

var signalSources: [DispatchSourceSignal] = []
func installSignalHandlers() {
    for signalNumber in [SIGINT, SIGTERM] {
        signal(signalNumber, SIG_IGN)
        let source = DispatchSource.makeSignalSource(signal: signalNumber, queue: .main)
        source.setEventHandler {
            writer.stop()
            exit(0)
        }
        source.resume()
        signalSources.append(source)
    }
}
installSignalHandlers()

NotificationCenter.default.addObserver(
    forName: AVCaptureSession.runtimeErrorNotification,
    object: writer.sessionObject(),
    queue: .main
) { _ in
    fail("投屏采集运行时错误，请重新连接 iPhone。", code: 3)
}

NotificationCenter.default.addObserver(
    forName: AVCaptureDevice.wasDisconnectedNotification,
    object: nil,
    queue: .main
) { notification in
    if let gone = notification.object as? AVCaptureDevice, gone.uniqueID == uniqueID {
        fail("iPhone 已断开，投屏已停止。", code: 4)
    }
}

FileHandle.standardError.write(Data("[ios-capture] capturing\n".utf8))
RunLoop.main.run()

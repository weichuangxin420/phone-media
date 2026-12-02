// Phone Media：iPhone USB 投屏采集辅助进程（macOS）。
//
// iPhone 的屏幕在 CoreMediaIO 里是一个 muxed 的 external 采集设备，只有在进程内
// 打开 kCMIOHardwarePropertyAllowScreenCaptureDevices 后才会被 AVFoundation 枚举。
// ffmpeg 的 avfoundation 输入只枚举 video 设备，拿不到它，所以用这个原生小工具：
//   --list                 输出 JSON 设备列表后退出
//   --device-name <name>   在同一进程内唯一选中屏幕、绑定 uniqueID 并持续采集
// 默认兼容 JPEG；--format h264 使用 VideoToolbox 输出带 PTS 的有界 Annex-B。
// --max-short-edge 用于 H.264 的 1080p/720p；不放大、不通过 JPEG 中转。
import Foundation
import AudioToolbox
import AVFoundation
import CoreMediaIO
import CoreImage
import CoreGraphics
import VideoToolbox

let listOnly = CommandLine.arguments.contains("--list")

func argumentValue(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let index = args.firstIndex(of: name), index + 1 < args.count else { return nil }
    return args[index + 1]
}

func scaledCaptureSize(width: Int, height: Int, shortEdge: Int) -> (Int, Int) {
    guard shortEdge > 0 && min(width, height) > shortEdge else { return (width, height) }
    // 短边先固定成整数，再计算长边，避免 720/1206*1206 的浮点误差
    // 被偶数向下取整成 718。两边对齐 2 像素，不放大源画面。
    let edge = max(2, shortEdge / 2 * 2)
    if width <= height { return (edge, max(2, height * edge / width / 2 * 2)) }
    return (max(2, width * edge / height / 2 * 2), edge)
}

// 纯几何诊断，不请求权限、不枚举设备，供跨档位回归使用。
if CommandLine.arguments.contains("--check-geometry") {
    guard let width = Int(argumentValue("--width") ?? ""), (1...16384).contains(width),
          let height = Int(argumentValue("--height") ?? ""), (1...16384).contains(height),
          let edge = Int(argumentValue("--max-short-edge") ?? ""), (0...16384).contains(edge) else { exit(2) }
    let size = scaledCaptureSize(width: width, height: height, shortEdge: edge)
    print("{\"width\":\(size.0),\"height\":\(size.1)}")
    exit(0)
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

func ensureAudioAccess() -> Bool {
    switch AVCaptureDevice.authorizationStatus(for: .audio) {
    case .authorized:
        return true
    case .denied, .restricted:
        FileHandle.standardError.write(Data("[ios-capture] audio permission denied; video only\n".utf8))
        return false
    case .notDetermined:
        FileHandle.standardError.write(Data("[ios-capture] requesting audio permission\n".utf8))
        let semaphore = DispatchSemaphore(value: 0)
        var granted = false
        AVCaptureDevice.requestAccess(for: .audio) { allowed in
            granted = allowed
            semaphore.signal()
        }
        // 音频只是附加能力：用户没及时响应时不能把画面一起卡住。
        if semaphore.wait(timeout: .now() + 10) == .timedOut {
            FileHandle.standardError.write(Data("[ios-capture] audio permission timeout; video only\n".utf8))
            return false
        }
        if !granted {
            FileHandle.standardError.write(Data("[ios-capture] audio permission denied; video only\n".utf8))
        }
        return granted
    @unknown default:
        return false
    }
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
            fail("检测到同名的多台 iPhone，无法唯一确认投屏目标。请断开其他同名设备后重试。", code: 13)
        }
        if let selected = matches.first { return selected }
        RunLoop.current.run(until: Date().addingTimeInterval(0.15))
    } while Date() < deadline
    fail("没有找到所选 iPhone 的 USB 屏幕通道。请保持手机解锁且屏幕点亮，确认已信任此电脑后重试。", code: 13)
}

// CMIO 屏幕发现进程退出后，通道会被释放；不能把一次 --list 的结果
// 交给第二个进程重新打开。选择、uniqueID 绑定和采集必须由同一个进程拥有。
let device = waitForTargetDevice(name: deviceName)
let uniqueID = device.uniqueID

let maxHeight = Int(argumentValue("--max-height") ?? "") ?? 0
let targetFPS = min(60.0, max(1.0, Double(argumentValue("--fps") ?? "") ?? 30.0))
let jpegQuality = min(1.0, max(0.2, Double(argumentValue("--jpeg-quality") ?? "") ?? 0.72))
let h264Output = argumentValue("--format") == "h264"
let maxShortEdge = max(0, Int(argumentValue("--max-short-edge") ?? "") ?? 0)
let videoBitrate = max(1_000_000, min(80_000_000, Int(argumentValue("--bitrate") ?? "") ?? 30_000_000))
// 音频走独立回环 TCP，不混入 stdout 的 H.264 帧协议；参数缺省时保持纯视频。
let audioPort = Int(argumentValue("--audio-port") ?? "") ?? 0
let audioToken = argumentValue("--audio-token") ?? ""

// stdout: 与 Android H.264 相同的有界帧协议；保留采集 PTS，不转 JPEG。
final class H264Writer: @unchecked Sendable {
    private var encoder: VTCompressionSession?
    private var dimensions = (0, 0)
    private var wroteHeader = false
    private let lock = NSLock()
    private let bitrate: Int
    private let fps: Double
    private let inFlight = DispatchSemaphore(value: 3)

    init(bitrate: Int, fps: Double) { self.bitrate = bitrate; self.fps = fps }

    private func integer<T: FixedWidthInteger>(_ value: T) -> Data {
        var encoded = value.bigEndian
        return withUnsafeBytes(of: &encoded) { Data($0) }
    }

    private func packet(_ data: Data, flags: UInt64) {
        guard !data.isEmpty && data.count <= 8 * 1024 * 1024 else { return }
        do {
            try FileHandle.standardOutput.write(contentsOf: integer(flags) + integer(UInt32(data.count)) + data)
        } catch { exit(0) } // 消费者关闭即退出，不留硬件编码器/USB 会话。
    }

    private func receive(_ sample: CMSampleBuffer) {
        guard CMSampleBufferDataIsReady(sample), let format = CMSampleBufferGetFormatDescription(sample),
              let block = CMSampleBufferGetDataBuffer(sample) else { return }
        let size = CMBlockBufferGetDataLength(block)
        guard size > 0 && size <= 8 * 1024 * 1024 else { return }
        let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: false) as? [[CFString: Any]]
        let key = (attachments?.first?[kCMSampleAttachmentKey_NotSync] as? Bool) != true
        lock.lock()
        defer { lock.unlock() }
        if !wroteHeader {
            let dims = CMVideoFormatDescriptionGetDimensions(format)
            do {
                try FileHandle.standardOutput.write(contentsOf: integer(UInt32(0x68323634)) + integer(UInt32(dims.width)) + integer(UInt32(dims.height)))
            } catch { exit(0) }
            wroteHeader = true
        }
        if key {
            var config = Data()
            for index in 0..<2 {
                var parameter: UnsafePointer<UInt8>?
                var length = 0
                var count = 0
                var nalLength: Int32 = 0
                let result = CMVideoFormatDescriptionGetH264ParameterSetAtIndex(format, parameterSetIndex: index,
                    parameterSetPointerOut: &parameter, parameterSetSizeOut: &length,
                    parameterSetCountOut: &count, nalUnitHeaderLengthOut: &nalLength)
                guard result == noErr, let bytes = parameter, length > 0 && length < 65536 else { return }
                config.append(contentsOf: [0, 0, 0, 1])
                config.append(bytes, count: length)
            }
            packet(config, flags: 1 << 63)
        }
        var avcc = Data(count: size)
        let copied = avcc.withUnsafeMutableBytes { bytes in
            CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: size, destination: bytes.baseAddress!)
        }
        guard copied == noErr else { return }
        var annex = Data()
        var offset = 0
        while offset + 4 <= avcc.count {
            let length = avcc[offset..<offset+4].reduce(0) { ($0 << 8) | Int($1) }
            offset += 4
            guard length > 0 && length <= avcc.count - offset else { return }
            annex.append(contentsOf: [0, 0, 0, 1])
            annex.append(avcc[offset..<offset+length])
            offset += length
        }
        guard offset == avcc.count else { return }
        let seconds = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sample))
        guard seconds.isFinite && seconds >= 0 && seconds < Double(1 << 52) / 1_000_000 else { return }
        packet(annex, flags: UInt64(seconds * 1_000_000) | (key ? 1 << 62 : 0))
    }

    func encode(_ buffer: CVPixelBuffer, pts: CMTime) {
        let width = CVPixelBufferGetWidth(buffer), height = CVPixelBufferGetHeight(buffer)
        if encoder == nil || dimensions.0 != width || dimensions.1 != height {
            close()
            dimensions = (width, height)
            let callback: VTCompressionOutputCallback = { owner, _, status, _, sample in
                guard let owner = owner else { return }
                let writer = Unmanaged<H264Writer>.fromOpaque(owner).takeUnretainedValue()
                defer { writer.inFlight.signal() }
                if status == noErr, let sample = sample { writer.receive(sample) }
            }
            let result = VTCompressionSessionCreate(allocator: kCFAllocatorDefault, width: Int32(width), height: Int32(height),
                codecType: kCMVideoCodecType_H264,
                encoderSpecification: [kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder: true] as CFDictionary,
                imageBufferAttributes: nil,
                compressedDataAllocator: nil, outputCallback: callback,
                refcon: Unmanaged.passUnretained(self).toOpaque(), compressionSessionOut: &encoder)
            guard result == noErr, let session = encoder else { fail("无法创建 H.264 编码器。", code: 12) }
            VTSessionSetProperty(session, key: kVTCompressionPropertyKey_RealTime, value: kCFBooleanTrue)
            VTSessionSetProperty(session, key: kVTCompressionPropertyKey_AllowFrameReordering, value: kCFBooleanFalse)
            VTSessionSetProperty(session, key: kVTCompressionPropertyKey_AverageBitRate, value: bitrate as CFNumber)
            VTSessionSetProperty(session, key: kVTCompressionPropertyKey_ExpectedFrameRate, value: fps as CFNumber)
            VTSessionSetProperty(session, key: kVTCompressionPropertyKey_MaxKeyFrameInterval, value: max(1, Int(fps)) as CFNumber)
            VTSessionSetProperty(session, key: kVTCompressionPropertyKey_ProfileLevel, value: kVTProfileLevel_H264_High_AutoLevel)
            guard VTCompressionSessionPrepareToEncodeFrames(session) == noErr else { fail("H.264 编码器初始化失败。", code: 12) }
        }
        guard let session = encoder else { return }
        // 编码器落后时直接丢弃新帧，不排队占用任意数量的手机原始像素缓冲。
        guard inFlight.wait(timeout: .now()) == .success else { return }
        let result = VTCompressionSessionEncodeFrame(session, imageBuffer: buffer, presentationTimeStamp: pts,
            duration: CMTime(value: 1, timescale: Int32(max(1, fps))), frameProperties: nil, sourceFrameRefcon: nil, infoFlagsOut: nil)
        if result != noErr { inFlight.signal(); fail("H.264 帧编码失败。", code: 12) }
    }

    func close() {
        if let session = encoder {
            VTCompressionSessionCompleteFrames(session, untilPresentationTimeStamp: .invalid)
            VTCompressionSessionInvalidate(session)
            encoder = nil
        }
    }
}

// iPhone 屏幕的 muxed 采集设备同时提供音频。这里用独立回环 TCP 把 48 kHz /
// 双声道 / 16-bit 小端 PCM 交给 Python，避免和 stdout 的 H.264 帧协议混流。
// Python 先监听并校验 token，本进程连上后先写 token 行与 16 字节 PMDA 头。
final class AudioWriter: NSObject, AVCaptureAudioDataOutputSampleBufferDelegate, @unchecked Sendable {
    let queue = DispatchQueue(label: "pmd.ios.audio")
    private let port: Int
    private let token: String
    private let lock = NSLock()
    private var handle: FileHandle?
    private var disabled = false
    private var loggedFormat = false

    init(port: Int, token: String) {
        self.port = port
        self.token = token
    }

    private func integer<T: FixedWidthInteger>(_ value: T) -> Data {
        var encoded = value.bigEndian
        return withUnsafeBytes(of: &encoded) { Data($0) }
    }

    func connectToBridge() {
        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = in_port_t(UInt16(port).bigEndian)
        address.sin_addr.s_addr = inet_addr("127.0.0.1")
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { disable("socket"); return }
        var noSigPipe: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, socklen_t(MemoryLayout<Int32>.size))
        let connected = withUnsafePointer(to: &address) { pointer in
            pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard connected == 0 else {
            close(fd)
            disable("connect")
            return
        }
        let stream = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        do {
            try stream.write(contentsOf: Data((token + "\n").utf8))
            let header = integer(UInt32(0x504d4441))
                + integer(UInt16(1)) + integer(UInt16(1))
                + integer(UInt32(48000)) + integer(UInt32(2))
            try stream.write(contentsOf: header)
            lock.lock()
            handle = stream
            lock.unlock()
            FileHandle.standardError.write(Data("[ios-capture] audio connected\n".utf8))
        } catch {
            try? stream.close()
            disable("handshake")
        }
    }

    func disable(_ reason: String) {
        lock.lock()
        if disabled {
            lock.unlock()
            return
        }
        disabled = true
        let stream = handle
        handle = nil
        lock.unlock()
        try? stream?.close()
        FileHandle.standardError.write(Data("[ios-capture] audio disabled reason=\(reason)\n".utf8))
    }

    func stop() {
        lock.lock()
        disabled = true
        let stream = handle
        handle = nil
        lock.unlock()
        try? stream?.close()
    }

    func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        lock.lock()
        let stream = handle
        let unavailable = disabled
        lock.unlock()
        guard !unavailable, let stream = stream else { return }
        guard CMSampleBufferDataIsReady(sampleBuffer),
              let format = CMSampleBufferGetFormatDescription(sampleBuffer),
              let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(format)?.pointee else {
            return
        }
        if !loggedFormat {
            loggedFormat = true
            FileHandle.standardError.write(Data(
                "[ios-capture] audio format id=\(asbd.mFormatID) rate=\(asbd.mSampleRate) channels=\(asbd.mChannelsPerFrame) bits=\(asbd.mBitsPerChannel) flags=\(asbd.mFormatFlags)\n".utf8
            ))
        }
        // 播放端按固定 s16le 解释；格式不符时宁可不出声，也不送错字节。
        guard asbd.mFormatID == kAudioFormatLinearPCM,
              asbd.mBitsPerChannel == 16,
              asbd.mChannelsPerFrame == 2,
              asbd.mSampleRate >= 47999 && asbd.mSampleRate <= 48001,
              (asbd.mFormatFlags & kAudioFormatFlagIsSignedInteger) != 0,
              (asbd.mFormatFlags & kAudioFormatFlagIsFloat) == 0,
              (asbd.mFormatFlags & kAudioFormatFlagIsBigEndian) == 0,
              (asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved) == 0 else {
            disable("format")
            return
        }
        var blockBuffer: CMBlockBuffer?
        var list = AudioBufferList()
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer,
            bufferListSizeNeededOut: nil,
            bufferListOut: &list,
            bufferListSize: MemoryLayout<AudioBufferList>.size,
            blockBufferAllocator: kCFAllocatorDefault,
            blockBufferMemoryAllocator: kCFAllocatorDefault,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment,
            blockBufferOut: &blockBuffer
        )
        guard status == noErr else { return }
        var data = Data()
        let buffers = UnsafeMutableAudioBufferListPointer(&list)
        for buffer in buffers {
            guard let bytes = buffer.mData, buffer.mDataByteSize > 0 else { continue }
            data.append(bytes.assumingMemoryBound(to: UInt8.self), count: Int(buffer.mDataByteSize))
        }
        guard !data.isEmpty else { return }
        do {
            try stream.write(contentsOf: data)
        } catch {
            disable("write")
        }
    }
}

final class FrameWriter: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate, @unchecked Sendable {
    private let session = AVCaptureSession()
    private let output = AVCaptureVideoDataOutput()
    private let audioOutput = AVCaptureAudioDataOutput()
    private let audioWriter: AudioWriter?
    private let context = CIContext(options: [.useSoftwareRenderer: false])
    private let writeLock = NSLock()
    private let frameQueue = DispatchQueue(label: "pmd.ios.frames")
    private let colorSpace = CGColorSpaceCreateDeviceRGB()
    private let maxHeight: Int
    private let interval: Double
    private let quality: Double
    private var nextEmit: Double = 0
    private var stopped = false
    private let h264: H264Writer? = h264Output ? H264Writer(bitrate: videoBitrate, fps: targetFPS) : nil
    private var scaledPool: CVPixelBufferPool?
    private var scaledSize = (0, 0)

    init(maxHeight: Int, targetFPS: Double, quality: Double, audioEnabled: Bool = true) {
        self.maxHeight = maxHeight
        self.interval = 1.0 / targetFPS
        self.quality = quality
        self.audioWriter = (audioEnabled && audioPort > 0 && !audioToken.isEmpty)
            ? AudioWriter(port: audioPort, token: audioToken)
            : nil
    }

    func start(device: AVCaptureDevice) {
        do {
            let input = try AVCaptureDeviceInput(device: device)
            session.beginConfiguration()
            // macOS 不提供 .inputPriority；保留 CMIO 屏幕通道的实际输入尺寸。
            guard session.canAddInput(input) else {
                fail("无法添加投屏输入。")
            }
            session.addInput(input)

            output.videoSettings = [
                kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA
            ]
            output.alwaysDiscardsLateVideoFrames = true
            output.setSampleBufferDelegate(self, queue: frameQueue)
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
            if let audioWriter = audioWriter {
                // 与 Wormhole 相同：muxed 屏幕设备在同一 session 内同时提供视频和
                // 音频。显式固定 48 kHz / 双声道 / 16-bit 小端，播放端不转码。
                audioOutput.audioSettings = [
                    AVFormatIDKey: kAudioFormatLinearPCM,
                    AVSampleRateKey: 48000.0,
                    AVNumberOfChannelsKey: 2,
                    AVLinearPCMBitDepthKey: 16,
                    AVLinearPCMIsFloatKey: false,
                    AVLinearPCMIsBigEndianKey: false,
                    AVLinearPCMIsNonInterleaved: false,
                ]
                audioOutput.setSampleBufferDelegate(audioWriter, queue: audioWriter.queue)
                if session.canAddOutput(audioOutput) {
                    session.addOutput(audioOutput)
                    audioWriter.connectToBridge()
                } else {
                    audioWriter.disable("output")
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
        if session.isRunning {
            session.stopRunning()
        }
        audioWriter?.stop()
        frameQueue.sync {
            stopped = true
            h264?.close()
            scaledPool = nil
        }
    }

    func captureOutput(
        _ output: AVCaptureOutput,
        didOutput sampleBuffer: CMSampleBuffer,
        from connection: AVCaptureConnection
    ) {
        if stopped { return }
        let now = CACurrentMediaTime()
        if now < nextEmit - 0.002 {
            return
        }
        nextEmit = max(nextEmit + interval, now)
        guard let buffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        if let encoder = h264 {
            let width = CVPixelBufferGetWidth(buffer), height = CVPixelBufferGetHeight(buffer)
            let scale = maxShortEdge > 0 ? min(1.0, Double(maxShortEdge) / Double(min(width, height))) : 1.0
            if scale < 1.0 {
                let (targetWidth, targetHeight) = scaledCaptureSize(width: width, height: height, shortEdge: maxShortEdge)
                if scaledPool == nil || scaledSize.0 != targetWidth || scaledSize.1 != targetHeight {
                    scaledPool = nil
                    scaledSize = (targetWidth, targetHeight)
                    let attributes: [String: Any] = [
                        kCVPixelBufferWidthKey as String: targetWidth,
                        kCVPixelBufferHeightKey as String: targetHeight,
                        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA,
                        kCVPixelBufferIOSurfacePropertiesKey as String: [:],
                    ]
                    guard CVPixelBufferPoolCreate(kCFAllocatorDefault, nil, attributes as CFDictionary, &scaledPool) == kCVReturnSuccess else { return }
                }
                guard let pool = scaledPool else { return }
                var scaledBuffer: CVPixelBuffer?
                let bounds = [kCVPixelBufferPoolAllocationThresholdKey as String: 3] as CFDictionary
                guard CVPixelBufferPoolCreatePixelBufferWithAuxAttributes(kCFAllocatorDefault, pool, bounds, &scaledBuffer) == kCVReturnSuccess,
                      let scaled = scaledBuffer else { return }
                let image = CIImage(cvPixelBuffer: buffer).transformed(by: CGAffineTransform(scaleX: CGFloat(targetWidth) / CGFloat(width), y: CGFloat(targetHeight) / CGFloat(height)))
                context.render(image, to: scaled, bounds: CGRect(x: 0, y: 0, width: targetWidth, height: targetHeight), colorSpace: colorSpace)
                encoder.encode(scaled, pts: CMSampleBufferGetPresentationTimeStamp(sampleBuffer))
            } else {
                encoder.encode(buffer, pts: CMSampleBufferGetPresentationTimeStamp(sampleBuffer))
            }
            return
        }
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
            exit(0)
        }
    }
}

let audioEnabled = (audioPort > 0 && !audioToken.isEmpty) ? ensureAudioAccess() : false
let writer = FrameWriter(
    maxHeight: maxHeight, targetFPS: targetFPS, quality: jpegQuality, audioEnabled: audioEnabled
)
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

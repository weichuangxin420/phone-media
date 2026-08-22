import Foundation
import ImageCaptureCore

private struct MediaRecord: Codable {
    let id: String
    let filename: String
    let kind: String
    let createdAt: Double
    let size: Int64
    let width: Int
    let height: Int
    let duration: Double
    var thumbnailPath: String?

    enum CodingKeys: String, CodingKey {
        case id, filename, kind, size, width, height, duration
        case createdAt = "created_at"
        case thumbnailPath = "thumbnail_path"
    }
}

private struct DeviceRecord: Codable {
    let id: String
    let name: String
    let transport: String
    let locked: Bool
    let accessRestricted: Bool
    let iCloudPhotosEnabled: Bool

    enum CodingKeys: String, CodingKey {
        case id, name, transport, locked
        case accessRestricted = "access_restricted"
        case iCloudPhotosEnabled = "icloud_photos_enabled"
    }
}

private struct ListResponse: Codable {
    let ok: Bool
    let device: DeviceRecord?
    let items: [MediaRecord]
    let error: String?
}

private struct DownloadRecord: Codable {
    let id: String
    let filename: String
    let path: String?
    let error: String?
}

private struct DownloadResponse: Codable {
    let ok: Bool
    let downloaded: [DownloadRecord]
    let error: String?
}

private enum HelperCommand {
    case list(limit: Int, thumbnailDirectory: URL?)
    case download(ids: Set<String>, destination: URL)
}

private func log(_ message: String) {
    guard let data = "[iphone-media-helper] \(message)\n".data(using: .utf8) else { return }
    FileHandle.standardError.write(data)
}

private func writeJSON<T: Encodable>(_ value: T) {
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    do {
        let data = try encoder.encode(value)
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data([0x0A]))
    } catch {
        log("JSON encoding failed: \(error)")
    }
}

private func parseCommand() -> HelperCommand {
    let arguments = Array(CommandLine.arguments.dropFirst())
    guard let command = arguments.first else {
        return .list(limit: 100, thumbnailDirectory: nil)
    }

    func value(after flag: String) -> String? {
        guard let index = arguments.firstIndex(of: flag), index + 1 < arguments.count else { return nil }
        return arguments[index + 1]
    }

    switch command {
    case "list":
        let limit = max(1, Int(value(after: "--limit") ?? "100") ?? 100)
        let directory = value(after: "--thumbnail-dir").map { URL(fileURLWithPath: $0, isDirectory: true) }
        return .list(limit: limit, thumbnailDirectory: directory)
    case "download":
        guard let rawIDs = value(after: "--ids"), let destination = value(after: "--destination") else {
            log("download requires --ids and --destination")
            exit(2)
        }
        let ids = Set(rawIDs.split(separator: ",").map(String.init))
        return .download(ids: ids, destination: URL(fileURLWithPath: destination, isDirectory: true))
    default:
        log("unsupported command: \(command)")
        exit(2)
    }
}

private final class ImageCaptureController: NSObject, ICDeviceBrowserDelegate, ICCameraDeviceDelegate {
    private let command: HelperCommand
    private let browser = ICDeviceBrowser()
    private var camera: ICCameraDevice?
    private var finished = false
    private var timeout: Timer?

    init(command: HelperCommand) {
        self.command = command
        super.init()
    }

    func start() {
        browser.delegate = self
        let rawMask = ICDeviceTypeMask.camera.rawValue | ICDeviceLocationTypeMask.local.rawValue
        browser.browsedDeviceTypeMask = ICDeviceTypeMask(rawValue: rawMask) ?? .camera
        browser.start()
        timeout = Timer.scheduledTimer(withTimeInterval: 30, repeats: false) { [weak self] _ in
            self?.fail("未发现可读取的 iPhone。请保持手机解锁，并确认已信任这台 Mac。")
        }
    }

    private func fail(_ message: String) {
        guard !finished else { return }
        finished = true
        timeout?.invalidate()
        switch command {
        case .list:
            writeJSON(ListResponse(ok: false, device: nil, items: [], error: message))
        case .download:
            writeJSON(DownloadResponse(ok: false, downloaded: [], error: message))
        }
        cleanupAndExit(code: 1)
    }

    private func cleanupAndExit(code: Int32) {
        if let camera, camera.hasOpenSession {
            camera.requestCloseSession()
        }
        browser.stop()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
            exit(code)
        }
    }

    func deviceBrowser(_ browser: ICDeviceBrowser, didAdd device: ICDevice, moreComing: Bool) {
        guard camera == nil, let cameraDevice = device as? ICCameraDevice else { return }
        log(
            "found device: \(cameraDevice.name ?? "iPhone") " +
            "via \(cameraDevice.transportType ?? "unknown") " +
            "locked=\(cameraDevice.isLocked) " +
            "accessRestricted=\(cameraDevice.isAccessRestrictedAppleDevice) " +
            "openSession=\(cameraDevice.hasOpenSession)"
        )
        camera = cameraDevice
        cameraDevice.delegate = self
        cameraDevice.requestOpenSession()
    }

    func deviceBrowser(_ browser: ICDeviceBrowser, didRemove device: ICDevice, moreGoing: Bool) {
        if device === camera, !finished {
            fail("iPhone 已断开连接。")
        }
    }

    func device(_ device: ICDevice, didOpenSessionWithError error: (any Error)?) {
        if let error {
            // Recent iOS versions can transiently report "Please unlock" here even
            // after pairing succeeded, while ptpcamerad continues enumerating the
            // already-authorized DCIM catalog. Treat the ready/catalog callback as
            // the source of truth and let the global timeout report a real failure.
            log("media session open deferred: \(error.localizedDescription)")
        } else {
            log("media session opened")
        }
    }

    func device(_ device: ICDevice, didCloseSessionWithError error: (any Error)?) {}

    func didRemove(_ device: ICDevice) {
        if !finished { fail("iPhone 已断开连接。") }
    }

    func deviceDidBecomeReady(withCompleteContentCatalog device: ICCameraDevice) {
        guard !finished else { return }
        timeout?.invalidate()
        let files = (device.mediaFiles ?? []).compactMap { $0 as? ICCameraFile }
        log(
            "content catalog ready: \(files.count) media files " +
            "locked=\(device.isLocked) accessRestricted=\(device.isAccessRestrictedAppleDevice)"
        )
        guard !files.isEmpty else {
            fail(
                device.isAccessRestrictedAppleDevice
                    ? "iPhone 未向电脑开放媒体内容。请保持屏幕解锁，并在手机上确认允许访问照片。"
                    : "iPhone 的相机胶卷中没有可读取的本地照片或视频。"
            )
            return
        }
        switch command {
        case let .list(limit, thumbnailDirectory):
            list(files: files, device: device, limit: limit, thumbnailDirectory: thumbnailDirectory)
        case let .download(ids, destination):
            download(files: files, ids: ids, destination: destination)
        }
    }

    private func record(for file: ICCameraFile) -> MediaRecord {
        let filename = file.originalFilename ?? file.name ?? "未命名媒体"
        let lowercased = filename.lowercased()
        let movieExtensions = [".mov", ".mp4", ".m4v", ".avi", ".mkv"]
        let kind = file.duration > 0 || movieExtensions.contains(where: lowercased.hasSuffix) ? "video" : "image"
        let date = file.creationDate ?? file.modificationDate ?? Date.distantPast
        return MediaRecord(
            id: String(file.ptpObjectHandle),
            filename: filename,
            kind: kind,
            createdAt: date.timeIntervalSince1970,
            size: Int64(file.fileSize),
            width: file.width,
            height: file.height,
            duration: file.duration,
            thumbnailPath: nil
        )
    }

    private func list(files: [ICCameraFile], device: ICCameraDevice, limit: Int, thumbnailDirectory: URL?) {
        let sortedFiles = files.sorted {
            ($0.creationDate ?? $0.modificationDate ?? .distantPast) > ($1.creationDate ?? $1.modificationDate ?? .distantPast)
        }
        let selectedFiles = Array(sortedFiles.prefix(limit))
        var records = selectedFiles.map(record(for:))

        let deviceRecord = DeviceRecord(
            id: device.uuidString ?? "iphone",
            name: device.name ?? "iPhone",
            transport: device.transportType ?? "USB",
            locked: device.isLocked,
            accessRestricted: device.isAccessRestrictedAppleDevice,
            iCloudPhotosEnabled: device.iCloudPhotosEnabled
        )

        guard let thumbnailDirectory, !selectedFiles.isEmpty else {
            finished = true
            writeJSON(ListResponse(ok: true, device: deviceRecord, items: records, error: nil))
            cleanupAndExit(code: 0)
            return
        }

        do {
            try FileManager.default.createDirectory(at: thumbnailDirectory, withIntermediateDirectories: true)
        } catch {
            log("cannot create thumbnail directory: \(error)")
        }

        let group = DispatchGroup()
        let lock = NSLock()
        for (index, file) in selectedFiles.enumerated() {
            group.enter()
            file.requestThumbnailData(options: nil) { data, error in
                defer { group.leave() }
                guard let data, error == nil else { return }
                let path = thumbnailDirectory.appendingPathComponent("\(file.ptpObjectHandle).jpg")
                do {
                    try data.write(to: path, options: .atomic)
                    lock.lock()
                    records[index].thumbnailPath = path.path
                    lock.unlock()
                } catch {
                    log("thumbnail write failed for \(file.name ?? "unknown"): \(error)")
                }
            }
        }
        group.notify(queue: .main) { [weak self] in
            guard let self, !self.finished else { return }
            self.finished = true
            writeJSON(ListResponse(ok: true, device: deviceRecord, items: records, error: nil))
            self.cleanupAndExit(code: 0)
        }
    }

    private func download(files: [ICCameraFile], ids: Set<String>, destination: URL) {
        let selectedFiles = files.filter { ids.contains(String($0.ptpObjectHandle)) }
        guard !selectedFiles.isEmpty else {
            finished = true
            writeJSON(DownloadResponse(ok: false, downloaded: [], error: "没有找到要下载的媒体，设备内容可能已经变化。"))
            cleanupAndExit(code: 1)
            return
        }
        do {
            try FileManager.default.createDirectory(at: destination, withIntermediateDirectories: true)
        } catch {
            fail("无法创建下载目录：\(error.localizedDescription)")
            return
        }

        var results: [DownloadRecord] = []
        func downloadNext(_ index: Int) {
            if index >= selectedFiles.count {
                self.finished = true
                writeJSON(DownloadResponse(ok: results.allSatisfy { $0.error == nil }, downloaded: results, error: nil))
                self.cleanupAndExit(code: results.allSatisfy { $0.error == nil } ? 0 : 1)
                return
            }
            let file = selectedFiles[index]
            let filename = file.originalFilename ?? file.name ?? "media-\(file.ptpObjectHandle)"
            let options: [ICDownloadOption: Any] = [
                .downloadsDirectoryURL: destination,
                .saveAsFilename: filename,
                .overwrite: false,
            ]
            file.requestDownload(options: options) { returnedFilename, error in
                let finalName = returnedFilename ?? filename
                let finalPath = destination.appendingPathComponent(finalName).path
                results.append(
                    DownloadRecord(
                        id: String(file.ptpObjectHandle),
                        filename: finalName,
                        path: error == nil ? finalPath : nil,
                        error: error?.localizedDescription
                    )
                )
                downloadNext(index + 1)
            }
        }
        downloadNext(0)
    }

    func cameraDevice(_ camera: ICCameraDevice, didAdd items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didRemove items: [ICCameraItem]) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveThumbnail thumbnail: CGImage?, for item: ICCameraItem, error: (any Error)?) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceiveMetadata metadata: [AnyHashable: Any]?, for item: ICCameraItem, error: (any Error)?) {}
    func cameraDevice(_ camera: ICCameraDevice, didRenameItems items: [ICCameraItem]) {}
    func cameraDeviceDidChangeCapability(_ camera: ICCameraDevice) {}
    func cameraDevice(_ camera: ICCameraDevice, didReceivePTPEvent eventData: Data) {}
    func cameraDeviceDidRemoveAccessRestriction(_ device: ICDevice) {}
    func cameraDeviceDidEnableAccessRestriction(_ device: ICDevice) {}
}

private let controller = ImageCaptureController(command: parseCommand())
controller.start()
RunLoop.main.run()

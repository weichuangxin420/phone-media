import Foundation
import Darwin
import CoreGraphics
import ImageIO
import Vision

/// 本机 OCR helper：stdin PNG 或 --image 路径，stdout 单行 JSON。
/// 只使用 Apple Vision；不联网、不写文件、不记录识别文字。
private let maxInputBytes = 20 * 1024 * 1024
private let maxImagePixels = 40_000_000
private let maxItems = 200
private let maxTextCharacters = 2000
private let maxOutputBytes = 512 * 1024

private struct PixelBox: Encodable {
    let x: Int
    let y: Int
    let w: Int
    let h: Int
}

private struct NormalizedBox: Encodable {
    let x: Double
    let y: Double
    let w: Double
    let h: Double
}

private struct OcrItem: Encodable {
    let text: String
    let confidence: Double
    let box: PixelBox
    let normalized: NormalizedBox
}

private struct OcrOutput: Encodable {
    let width: Int
    let height: Int
    let elapsedMs: Int
    let items: [OcrItem]
}

private func fail(_ message: String, code: Int32) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(code)
}

private func usage() {
    print("用法: pmd-ocr [--image <png路径>] [--fast]")
    print("默认 accurate；未指定 --image 时从 stdin 读取 PNG。")
}

private func readStandardInput() -> Data {
    var data = Data()
    let chunkSize = 64 * 1024
    while true {
        let chunk = FileHandle.standardInput.readData(ofLength: chunkSize)
        if chunk.isEmpty { break }
        if data.count > maxInputBytes - chunk.count {
            fail("输入 PNG 超过 20 MiB 上限。", code: 2)
        }
        data.append(chunk)
    }
    return data
}

private func loadInput(imagePath: String?) -> Data {
    if let path = imagePath {
        let url = URL(fileURLWithPath: path)
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: path),
              (attrs[.type] as? FileAttributeType) == .typeRegular,
              let size = attrs[.size] as? NSNumber, size.intValue > 0 else {
            fail("图片文件不存在、不是普通文件或为空。", code: 2)
        }
        if size.intValue > maxInputBytes {
            fail("图片超过 20 MiB 上限。", code: 2)
        }
        do {
            let data = try Data(contentsOf: url, options: [.mappedIfSafe])
            if data.count > maxInputBytes {
                fail("图片超过 20 MiB 上限。", code: 2)
            }
            return data
        } catch {
            fail("无法读取图片文件。", code: 3)
        }
    }
    return readStandardInput()
}

private func isPNG(_ data: Data) -> Bool {
    let signature: [UInt8] = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]
    return data.count >= signature.count && Array(data.prefix(signature.count)) == signature
}

private func pixelBox(_ box: CGRect, width: Int, height: Int) -> PixelBox {
    let nx = min(1.0, max(0.0, Double(box.minX)))
    let ny = min(1.0, max(0.0, 1.0 - Double(box.maxY)))
    let nw = min(1.0 - nx, max(0.0, Double(box.width)))
    let nh = min(1.0 - ny, max(0.0, Double(box.height)))
    let x = min(width - 1, max(0, Int((nx * Double(width)).rounded())))
    let y = min(height - 1, max(0, Int((ny * Double(height)).rounded())))
    let w = max(1, min(width - x, Int((nw * Double(width)).rounded())))
    let h = max(1, min(height - y, Int((nh * Double(height)).rounded())))
    return PixelBox(x: x, y: y, w: w, h: h)
}

private func normalizedBox(_ box: CGRect) -> NormalizedBox {
    let x = min(1.0, max(0.0, Double(box.minX)))
    let y = min(1.0, max(0.0, 1.0 - Double(box.maxY)))
    let w = min(1.0 - x, max(0.0, Double(box.width)))
    let h = min(1.0 - y, max(0.0, Double(box.height)))
    return NormalizedBox(x: x, y: y, w: w, h: h)
}

private func recognize(_ data: Data, fast: Bool) -> OcrOutput {
    let started = DispatchTime.now().uptimeNanoseconds
    guard isPNG(data) else { fail("输入不是有效 PNG。", code: 2) }
    guard let source = CGImageSourceCreateWithData(data as CFData, nil),
          CGImageSourceGetCount(source) > 0,
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        fail("无法解析 PNG 图片。", code: 3)
    }
    let width = image.width
    let height = image.height
    guard width > 0, height > 0, width <= 16384, height <= 16384,
          width <= maxImagePixels / height else {
        fail("图片尺寸超过 40 兆像素上限。", code: 3)
    }

    let request = VNRecognizeTextRequest()
    request.recognitionLevel = fast ? .fast : .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = true
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    do {
        try handler.perform([request])
    } catch {
        fail("文字识别失败。", code: 4)
    }
    guard let observations = request.results else {
        fail("文字识别没有返回结果。", code: 4)
    }

    // Vision 的 boundingBox 原点在左下；按阅读顺序（从上到下、从左到右）输出。
    let ordered = observations.sorted { lhs, rhs in
        let topDelta = abs(lhs.boundingBox.maxY - rhs.boundingBox.maxY)
        if topDelta > 0.01 { return lhs.boundingBox.maxY > rhs.boundingBox.maxY }
        return lhs.boundingBox.minX < rhs.boundingBox.minX
    }

    var items: [OcrItem] = []
    for observation in ordered {
        if items.count >= maxItems { break }
        guard let candidate = observation.topCandidates(1).first else { continue }
        var text = candidate.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.isEmpty { continue }
        if text.count > maxTextCharacters {
            text = String(text.prefix(maxTextCharacters))
        }
        let confidence = min(1.0, max(0.0, Double(candidate.confidence)))
        items.append(OcrItem(
            text: text,
            confidence: confidence,
            box: pixelBox(observation.boundingBox, width: width, height: height),
            normalized: normalizedBox(observation.boundingBox)
        ))
    }

    let elapsedMs = max(0, Int((DispatchTime.now().uptimeNanoseconds - started) / 1_000_000))
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes]
    var finalItems = items
    var payload = Data()
    while true {
        let output = OcrOutput(width: width, height: height, elapsedMs: elapsedMs, items: finalItems)
        do {
            payload = try encoder.encode(output)
        } catch {
            fail("无法生成 OCR JSON。", code: 5)
        }
        if payload.count <= maxOutputBytes { break }
        if finalItems.isEmpty { fail("识别结果超过输出字节上限。", code: 5) }
        finalItems.removeLast()
    }
    FileHandle.standardOutput.write(payload)
    FileHandle.standardOutput.write(Data([0x0a]))
    return OcrOutput(width: width, height: height, elapsedMs: elapsedMs, items: finalItems)
}

var imagePath: String? = nil
var fast = false
var index = 1
let arguments = CommandLine.arguments
while index < arguments.count {
    switch arguments[index] {
    case "--image":
        index += 1
        guard index < arguments.count, !arguments[index].hasPrefix("--") else {
            fail("--image 需要 PNG 文件路径。", code: 2)
        }
        imagePath = arguments[index]
    case "--fast":
        fast = true
    case "-h", "--help":
        usage()
        exit(0)
    default:
        fail("未知参数：\(arguments[index])", code: 2)
    }
    index += 1
}

_ = recognize(loadInput(imagePath: imagePath), fast: fast)
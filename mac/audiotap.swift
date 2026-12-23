// Помощник Говорилки для macOS.
//   --source system  весь системный звук через ScreenCaptureKit (по умолчанию)
//   --source mic     микрофон по умолчанию через AVAudioEngine, со сменой устройства на лету
//   --prompt         показать системный запрос на запись экрана, если доступа нет (только при старте записи
//                    по нажатию, не при переподключении: иначе запрос всплывал бы каждые десять секунд)
//   --source screen  запись экрана (M1 шаг 5): кадры "GSV1"+RGB24 в stdout, stderr — те же "ready"/"error: ..."
// stdout — сырой float32 моно 48 кГц (или кадры экрана в режиме screen), stderr — служебные строки: "ready", "error: ...", "waiting: permission",
// прочее — в лог. Завершается, когда закрывается stdin (родительский процесс остановил запись или упал).

import AVFoundation
import CoreGraphics
import CoreMedia
import CoreVideo
import Foundation
import ScreenCaptureKit

// Говорилка закрыла трубу (остановила запись) — не падаем от SIGPIPE посреди записи, а выходим по EOF stdin.
signal(SIGPIPE, SIG_IGN)

let sampleRate = 48_000
let reconnectAttempts = 10  // ~5 секунд на переключение AirPods между режимами
let reconnectDelayNs: UInt64 = 500_000_000

func report(_ line: String) {
    FileHandle.standardError.write((line + "\n").data(using: .utf8)!)
}

let arguments = CommandLine.arguments
let source = arguments.firstIndex(of: "--source").flatMap { $0 + 1 < arguments.count ? arguments[$0 + 1] : nil } ?? "system"
let mayPrompt = arguments.contains("--prompt")
func argumentValue(_ name: String) -> String? {
    guard let index = arguments.firstIndex(of: name), index + 1 < arguments.count else { return nil }
    return arguments[index + 1]
}
// режим --source screen (M1 шаг 5): параметры записи экрана
let screenFps = argumentValue("--fps").flatMap { Int($0) } ?? 30
let displayIndex = argumentValue("--display-index").flatMap { Int($0) } ?? 0
let screenWindowID = argumentValue("--window").flatMap { UInt32($0) } ?? 0
let excludeBundle = argumentValue("--exclude-bundle") ?? ""

/// Ошибка запуска системного звука строкой для Говорилки: отказ в доступе помечаем "permission: screen:",
/// чтобы приложение показало подсказку про разрешение, а не «устройство недоступно».
func describeSystemFailure(_ error: Error) -> String {
    let code = (error as NSError).code
    // -3801 — SCStreamError.userDeclined; запасной признак — система сама говорит, что доступа к записи нет
    if code == -3801 || !CGPreflightScreenCaptureAccess() {
        return "permission: screen: \(error.localizedDescription) (code \(code))"
    }
    return "\(error.localizedDescription) (code \(code))"
}

final class SystemTap: NSObject, SCStreamOutput, SCStreamDelegate {
    private var stream: SCStream?
    private let output = FileHandle.standardOutput
    private let audioQueue = DispatchQueue(label: "govorilka.audiotap")
    private let lock = NSLock()
    private var reconnecting = false

    func start() async throws {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        guard let display = content.displays.first else {
            throw NSError(domain: "audiotap", code: 1, userInfo: [NSLocalizedDescriptionKey: "не найден дисплей"])
        }
        let filter = SCContentFilter(display: display, excludingApplications: [], exceptingWindows: [])

        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.sampleRate = sampleRate
        config.channelCount = 1
        config.excludesCurrentProcessAudio = true
        // видео не нужно, но без него поток не стартует: берём крошечный кадр раз в секунду
        config.width = 2
        config.height = 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1)

        let stream = SCStream(filter: filter, configuration: config, delegate: self)
        try stream.addStreamOutput(self, type: .audio, sampleHandlerQueue: audioQueue)
        // кадры экрана принимаем и выбрасываем, иначе ScreenCaptureKit сыплет предупреждениями
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: DispatchQueue(label: "govorilka.screen"))
        try await stream.startCapture()
        lock.lock()
        let previous = self.stream
        self.stream = stream
        lock.unlock()
        if let previous { try? await previous.stopCapture() }  // старый поток не должен писать вперемешку с новым
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sampleBuffer.isValid else { return }
        var blockBuffer: CMBlockBuffer?
        var bufferList = AudioBufferList()
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sampleBuffer,
            bufferListSizeNeededOut: nil,
            bufferListOut: &bufferList,
            bufferListSize: MemoryLayout<AudioBufferList>.size,
            blockBufferAllocator: nil,
            blockBufferMemoryAllocator: nil,
            flags: 0,
            blockBufferOut: &blockBuffer
        )
        guard status == noErr, let data = bufferList.mBuffers.mData else { return }
        output.write(Data(bytes: data, count: Int(bufferList.mBuffers.mDataByteSize)))
    }

    // Подключили или сменили наушники — macOS может остановить поток системного звука. Вместо выхода
    // переподключаемся сами: иначе Говорилка молча теряет звук собеседников до следующего ручного переподключения.
    func stream(_ stream: SCStream, didStopWithError error: Error) {
        lock.lock()
        let alreadyReconnecting = reconnecting
        reconnecting = true
        if self.stream === stream { self.stream = nil }
        lock.unlock()
        if alreadyReconnecting { return }  // второе уведомление о той же остановке — цепочка уже идёт
        report("system audio stream stopped, reconnecting: \(error.localizedDescription)")
        reconnect(attempt: 1)
    }

    private func reconnect(attempt: Int) {
        Task {
            do {
                try await self.start()
                self.lock.lock()
                self.reconnecting = false
                self.lock.unlock()
                report("device changed")
            } catch {
                if attempt < reconnectAttempts {
                    try? await Task.sleep(nanoseconds: reconnectDelayNs)
                    reconnect(attempt: attempt + 1)
                } else {
                    report("error: \(describeSystemFailure(error))")
                    exit(2)
                }
            }
        }
    }
}

/// Запись экрана (M1 шаг 5): кадры ScreenCaptureKit в stdout бинарным протоколом —
/// заголовок "GSV1" + width/height/stride/length (UInt32 LE), затем RGB24 со stride=width*3.
/// Окно самого приложения исключаем фильтром по bundle id (FR-3), звук здесь не нужен —
/// его по-прежнему пишет отдельный процесс --source system.
final class ScreenTap: NSObject, SCStreamOutput, SCStreamDelegate {
    private var stream: SCStream?
    private let output = FileHandle.standardOutput
    private let videoQueue = DispatchQueue(label: "govorilka.screenvideo")
    private let writeLock = NSLock()
    private let fps: Int
    private let displayIndex: Int
    private let windowID: UInt32
    private let excludeBundle: String

    init(fps: Int, displayIndex: Int, windowID: UInt32, excludeBundle: String) {
        self.fps = fps
        self.displayIndex = displayIndex
        self.windowID = windowID
        self.excludeBundle = excludeBundle
    }

    func start() async throws {
        if !CGPreflightScreenCaptureAccess() {
            _ = CGRequestScreenCaptureAccess()  // системный запрос один раз; дальше решает пользователь в настройках
        }
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
        let config = SCStreamConfiguration()
        config.capturesAudio = false
        config.minimumFrameInterval = CMTime(value: 1, timescale: Int32(max(1, min(60, fps))))
        config.pixelFormat = kCVPixelFormatType_32BGRA
        let filter: SCContentFilter
        if windowID > 0 {
            guard let window = content.windows.first(where: { $0.windowID == windowID }) else {
                throw NSError(domain: "govorilka.screen", code: 1, userInfo: [NSLocalizedDescriptionKey: "не нашёл окно для записи"])
            }
            filter = SCContentFilter(desktopIndependentWindow: window)
            config.width = max(2, Int(window.frame.width))
            config.height = max(2, Int(window.frame.height))
        } else {
            guard let display = content.displays.indices.contains(displayIndex) ? content.displays[displayIndex] : content.displays.first else {
                throw NSError(domain: "govorilka.screen", code: 2, userInfo: [NSLocalizedDescriptionKey: "не найден дисплей"])
            }
            let excluding = content.applications.filter { $0.bundleIdentifier == excludeBundle }
            filter = SCContentFilter(display: display, excludingApplications: excluding, exceptingWindows: [])
            config.width = display.width
            config.height = display.height
        }
        let stream = SCStream(filter: filter, configuration: config, delegate: self)
        try stream.addStreamOutput(self, type: .screen, sampleHandlerQueue: videoQueue)
        try await stream.startCapture()
        self.stream = stream
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid, let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        CVPixelBufferLockBaseAddress(pixelBuffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixelBuffer, .readOnly) }
        let width = CVPixelBufferGetWidth(pixelBuffer)
        let height = CVPixelBufferGetHeight(pixelBuffer)
        let stride = CVPixelBufferGetBytesPerRow(pixelBuffer)
        guard width > 0, height > 0, let baseAddress = CVPixelBufferGetBaseAddress(pixelBuffer) else { return }
        let base = baseAddress.assumingMemoryBound(to: UInt8.self)
        var frame = Data(capacity: 20 + width * height * 3)
        frame.append(contentsOf: "GSV1".utf8)
        for value in [UInt32(width), UInt32(height), UInt32(width * 3), UInt32(width * height * 3)] {
            var little = value.littleEndian
            frame.append(Data(bytes: &little, count: MemoryLayout<UInt32>.size))
        }
        for y in 0..<height {
            let row = y * stride
            for x in 0..<width {
                let offset = row + x * 4  // BGRA → RGB: альфа не нужна
                frame.append(contentsOf: [base[offset + 2], base[offset + 1], base[offset]])
            }
        }
        writeLock.lock()
        output.write(frame)
        writeLock.unlock()
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        report("error: \(describeSystemFailure(error))")
        exit(2)
    }
}

/// Микрофон: AVAudioEngine с переводом в моно 48 кГц.
/// При смене устройства (AirPods, внешний микрофон) движок присылает уведомление — перезапускаемся.
/// Формат входа меняется на лету (AirPods в режиме гарнитуры дают 16–24 кГц вместо 48), поэтому подписку на звук
/// ставим в «родном» формате узла (format: nil), а переводчик формата пересоздаём, как только он поменялся.
final class MicTap {
    private let engine = AVAudioEngine()
    private let output = FileHandle.standardOutput
    private let outFormat = AVAudioFormat(
        commonFormat: .pcmFormatFloat32, sampleRate: Double(sampleRate), channels: 1, interleaved: false
    )!
    // переводчик и его формат трогает только поток звука (write): без гонки с перезапуском
    private var converter: AVAudioConverter?
    private var converterFormat: AVAudioFormat?
    private var observer: NSObjectProtocol?
    private var restarting = false  // уведомлений о смене устройства бывает несколько подряд: одна цепочка перезапуска

    private func startEngine() throws {
        let input = engine.inputNode
        let inFormat = input.outputFormat(forBus: 0)
        guard inFormat.sampleRate > 0, inFormat.channelCount > 0 else {
            throw NSError(domain: "audiotap", code: 2, userInfo: [NSLocalizedDescriptionKey: "микрофон не найден"])
        }
        input.installTap(onBus: 0, bufferSize: 4800, format: nil) { [weak self] buffer, _ in
            self?.write(buffer)
        }
        engine.prepare()
        do {
            try engine.start()
        } catch {
            input.removeTap(onBus: 0)
            throw error
        }
        if observer == nil {
            observer = NotificationCenter.default.addObserver(
                forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main
            ) { [weak self] _ in self?.deviceChanged() }
        }
    }

    /// Первый запуск тоже с повторами: AirPods, подключённые за секунду до записи, ещё переключаются между режимами.
    func start(attempt: Int = 1, onReady: @escaping () -> Void) {
        do {
            try startEngine()
            onReady()
        } catch {
            if attempt < reconnectAttempts {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.start(attempt: attempt + 1, onReady: onReady) }
            } else {
                report("error: микрофон не запустился: \(error.localizedDescription)")
                exit(1)
            }
        }
    }

    private func deviceChanged() {
        if restarting { return }
        restarting = true
        restart(attempt: 1)
    }

    /// Пока AirPods переключаются между режимами (наушники и микрофон), вход на короткое время без формата.
    /// Тогда пробуем снова через полсекунды, а не выходим: выход оставил бы Говорилку без микрофона.
    private func restart(attempt: Int) {
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        do {
            try startEngine()
            restarting = false
            report("device changed")
        } catch {
            if attempt < reconnectAttempts {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.restart(attempt: attempt + 1) }
            } else {
                report("error: не переподключился к микрофону: \(error.localizedDescription)")
                exit(3)
            }
        }
    }

    private func write(_ buffer: AVAudioPCMBuffer) {
        if converterFormat == nil || buffer.format != converterFormat! {
            guard let fresh = AVAudioConverter(from: buffer.format, to: outFormat) else { return }
            fresh.downmix = true
            converter = fresh
            converterFormat = buffer.format
        }
        guard let converter else { return }
        let ratio = outFormat.sampleRate / buffer.format.sampleRate
        let capacity = AVAudioFrameCount(Double(buffer.frameLength) * ratio) + 32
        guard let converted = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: capacity) else { return }
        var consumed = false
        var error: NSError?
        converter.convert(to: converted, error: &error) { _, status in
            if consumed {
                status.pointee = .noDataNow
                return nil
            }
            consumed = true
            status.pointee = .haveData
            return buffer
        }
        guard error == nil, let channel = converted.floatChannelData?[0], converted.frameLength > 0 else { return }
        output.write(Data(bytes: channel, count: Int(converted.frameLength) * MemoryLayout<Float>.size))
    }
}

// держим ссылки до конца процесса
let systemTap = SystemTap()
let micTap = MicTap()
let screenTap = ScreenTap(fps: screenFps, displayIndex: displayIndex, windowID: screenWindowID, excludeBundle: excludeBundle)

func failSystem(_ error: Error) -> Never {
    let description = describeSystemFailure(error)
    if description.hasPrefix("permission:") && mayPrompt {
        _ = CGRequestScreenCaptureAccess()  // показывает системный запрос и вносит приложение в список настроек
    }
    report("error: \(description)")
    exit(1)
}

func startMic() {
    micTap.start(onReady: { report("ready") })
}

switch source {
case "mic":
    DispatchQueue.main.async {
        // без проверки доступа AVAudioEngine при отказе не падает, а молча отдаёт тишину
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .denied, .restricted:
            report("error: permission: microphone: доступ запрещён в настройках")
            exit(1)
        case .notDetermined:
            report("waiting: permission")  // человек читает системный запрос: Говорилка подождёт дольше обычного
            AVCaptureDevice.requestAccess(for: .audio) { granted in
                DispatchQueue.main.async {
                    if granted {
                        startMic()
                    } else {
                        report("error: permission: microphone: пользователь отказал в доступе")
                        exit(1)
                    }
                }
            }
        default:
            startMic()
        }
    }
case "system":
    if mayPrompt && !CGPreflightScreenCaptureAccess() {
        report("waiting: permission")
    }
    Task {
        do {
            try await systemTap.start()
            report("ready")
        } catch {
            failSystem(error)
        }
    }
case "screen":
    Task {
        do {
            try await screenTap.start()
            report("ready")
        } catch {
            failSystem(error)
        }
    }
default:
    report("error: неизвестный источник \(source)")
    exit(64)
}

// читаем stdin до конца: EOF значит, что Говорилка закрыла запись
DispatchQueue.global().async {
    while !FileHandle.standardInput.availableData.isEmpty {}
    exit(0)
}

dispatchMain()

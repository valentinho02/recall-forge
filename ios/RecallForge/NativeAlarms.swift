import ActivityKit
import AlarmKit
import AppIntents
import AVFoundation
import Foundation
import SwiftUI
import UIKit

struct RecallMetadata: AlarmMetadata {}

/// System UI can stop an AlarmKit alarm even without solving the quiz.
/// Opening the companion returns to the pending server challenge.
struct OpenRecallQuiz: LiveActivityIntent {
    static var title: LocalizedStringResource = "RecallForge 문제 풀기"
    static var description = IntentDescription("미완료 기상 문제를 엽니다.")
    static var openAppWhenRun = true

    @Parameter(title: "알람 ID") var alarmID: String

    init() { alarmID = "" }
    init(alarmID: UUID) { self.alarmID = alarmID.uuidString }

    func perform() async throws -> some IntentResult {
        UserDefaults.standard.set(true, forKey: "recallforge.openQuiz")
        await MainActor.run {
            NotificationCenter.default.post(name: .recallQuizRequested, object: nil)
        }
        return .result()
    }
}

extension Notification.Name {
    static let recallQuizRequested = Notification.Name("recallforge.openQuiz")
}

struct ServerAlarm: Codable, Equatable {
    let alarm_id: UUID
    let label: String
    let hour: Int
    let minute: Int
    let timezone_name: String
    let weekdays: [Int]
    let enabled: Bool
    let due_at: String?
    let active: Bool

    var id: String { alarm_id.uuidString.lowercased() }
    var valid: Bool {
        (0...23).contains(hour) && (0...59).contains(minute)
            && !label.isEmpty && label.count <= 60 && weekdays.count <= 7
            && Set(weekdays).count == weekdays.count && weekdays.allSatisfy { (0...6).contains($0) }
            && TimeZone(identifier: timezone_name) != nil
    }

    var dueDate: Date? {
        guard let due_at else { return nil }
        let parser = ISO8601DateFormatter()
        parser.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = parser.date(from: due_at) { return date }
        parser.formatOptions = [.withInternetDateTime]
        return parser.date(from: due_at)
    }

    func sameSchedule(as other: ServerAlarm) -> Bool {
        label == other.label && hour == other.hour && minute == other.minute
        && timezone_name == other.timezone_name && weekdays == other.weekdays
        && (weekdays.isEmpty ? dueDate == other.dueDate : true)
    }

    var schedule: Alarm.Schedule? {
        if weekdays.isEmpty {
            guard let date = dueDate, date > Date() else { return nil }
            return .fixed(date)
        }
        // AlarmKit's weekly schedule follows device local time. Prevent a
        // mismatch if the server was configured in a different time zone.
        guard let zone = TimeZone(identifier: timezone_name),
              zone == .current || zone.identifier == TimeZone.current.identifier else { return nil }
        let days: [Locale.Weekday] = [.monday, .tuesday, .wednesday, .thursday, .friday, .saturday, .sunday]
        return .relative(.init(time: .init(hour: hour, minute: minute), repeats: .weekly(weekdays.map { days[$0] })))
    }
}

struct BridgeRequest: Decodable {
    let action: String
    let account: String?
    let alarms: [ServerAlarm]?
    let completed: [UUID]?
}

@MainActor
final class NativeAlarms: ObservableObject {
    @Published var status = "iPhone 시스템 알람"
    @Published var testing = false
    private let manager = AlarmManager.shared
    private let storeKey = "recallforge.nativeAlarms.v1"
    private let accountKey = "recallforge.nativeAlarmAccount.v1"
    private let testID = UUID(uuidString: "E163C01D-577C-42F1-9003-F1B941883C90")!
    private var inFlight = false
    private var player: AVAudioPlayer?
    private var pendingChallenge = false
    private var activeIDs: Set<UUID> = []

    private var stored: [String: ServerAlarm] {
        get {
            guard let data = UserDefaults.standard.data(forKey: storeKey),
                  let records = try? JSONDecoder().decode([String: ServerAlarm].self, from: data)
            else { return [:] }
            return records
        }
        set {
            if let data = try? JSONEncoder().encode(newValue) {
                UserDefaults.standard.set(data, forKey: storeKey)
            }
        }
    }

    private var authorization: String {
        switch manager.authorizationState {
        case .authorized: return "authorized"
        case .denied: return "denied"
        case .notDetermined: return "notDetermined"
        @unknown default: return "unknown"
        }
    }

    func authorize() async throws -> Bool {
        if manager.authorizationState == .authorized { return true }
        return try await manager.requestAuthorization() == .authorized
    }

    private func configuration(title: String, id: UUID, schedule: Alarm.Schedule, test: Bool = false) -> AlarmManager.AlarmConfiguration<RecallMetadata> {
        let open = AlarmButton(text: "문제 풀기", textColor: .white, systemImageName: "book.fill")
        let stop = AlarmButton(text: "중지", textColor: .white, systemImageName: "stop.circle")
        // The older initializer remains compatible with the original iOS 26 SDK.
        let alert = AlarmPresentation.Alert(
            title: LocalizedStringResource(stringLiteral: title),
            stopButton: stop,
            secondaryButton: test ? nil : open,
            secondaryButtonBehavior: test ? nil : .custom
        )
        let attributes = AlarmAttributes(presentation: AlarmPresentation(alert: alert),
                                         metadata: RecallMetadata(), tintColor: .orange)
        let intent = test ? nil : OpenRecallQuiz(alarmID: id)
        let sound: AlertConfiguration.AlertSound = Bundle.main.url(forResource: "RecallForgeAlarm", withExtension: "caf") == nil
            ? .default : .named("RecallForgeAlarm.caf")
        return .alarm(schedule: schedule, attributes: attributes, stopIntent: intent,
                      secondaryIntent: intent, sound: sound)
    }

    private func deviceAlarms() throws -> [UUID: Alarm] {
        Dictionary(uniqueKeysWithValues: try manager.alarms.map { ($0.id, $0) })
    }

    /// Local schedules survive termination. Server snapshots only reconcile
    /// when the app returns; an unreachable HTTP server never cancels them.
    func reconcile(account: String, rows: [ServerAlarm], completed: [UUID]) async throws -> [String: Any] {
        guard !inFlight else { throw NativeError.busy }
        guard !account.isEmpty, account.count <= 64, rows.count <= 20,
              Set(rows.map(\.alarm_id)).count == rows.count, rows.allSatisfy(\.valid),
              !rows.contains(where: { $0.alarm_id == testID }) else { throw NativeError.invalid }
        inFlight = true
        defer { inFlight = false }
        guard authorization == "authorized" else {
            pendingChallenge = rows.contains { $0.active }
            activeIDs = Set(rows.filter { $0.active }.map(\.alarm_id))
            stopForegroundAudio()
            return response(registered: [], errors: [:])
        }

        var records = stored
        var system = try deviceAlarms()
        var errors: [String: String] = [:]
        let desired = Dictionary(uniqueKeysWithValues: rows.filter(\.enabled).map { ($0.alarm_id, $0) })
        let currentAccount = UserDefaults.standard.string(forKey: accountKey)
        // All non-test schedules are owned by this companion. Cancel deleted,
        // disabled and previous-account alarms, not unrelated system alarms.
        for id in Array(system.keys) where id != testID && (desired[id] == nil || currentAccount != account) {
            do {
                try manager.cancel(id: id)
                system.removeValue(forKey: id)
                records.removeValue(forKey: id.uuidString.lowercased())
            } catch { errors[id.uuidString.lowercased()] = "기기 알람을 취소하지 못했습니다. 다시 동기화하세요." }
        }
        if currentAccount != account {
            // Do not claim a new account if some prior alarm failed cancellation.
            guard errors.isEmpty else {
                stored = records
                stopForegroundAudio()
                return response(registered: [], errors: errors)
            }
            records = [:]
            UserDefaults.standard.set(account, forKey: accountKey)
        }
        for id in completed where id != testID {
            if system[id]?.state == .alerting {
                do { try manager.stop(id: id) }
                catch { errors[id.uuidString.lowercased()] = "시스템 알람 중지를 확인하지 못했습니다." }
            }
        }
        system = try deviceAlarms()
        var registered: [String] = []
        for row in rows where row.enabled {
            let id = row.alarm_id
            if row.active, system[id]?.state == .alerting {
                registered.append(row.id)
                continue
            }
            if !row.active, let due = row.dueDate, due > Date(), system[id]?.state == .alerting {
                // A quiz completed on another device can advance the server
                // schedule even while this device is still ringing.
                do { try manager.stop(id: id); system = try deviceAlarms() }
                catch { errors[row.id] = "이전 회차의 시스템 알람 중지 실패"; continue }
            }
            if let prior = records[row.id], prior.sameSchedule(as: row), system[id] != nil,
               row.weekdays.isEmpty || row.schedule != nil {
                registered.append(row.id)
                continue
            }
            guard let schedule = row.schedule else {
                if row.active && row.weekdays.isEmpty { continue } // already due; in-app quiz still available
                errors[row.id] = "예약 시각 또는 기기 시간대가 달라 시스템 알람을 등록할 수 없습니다. 시간대를 확인하세요."
                if system[id] != nil {
                    do { try manager.cancel(id: id); records.removeValue(forKey: row.id) }
                    catch { errors[row.id] = "기존 기기 알람의 취소도 실패했습니다." }
                }
                continue
            }
            do {
                if system[id] != nil { try manager.cancel(id: id); records.removeValue(forKey: row.id) }
                // Store the desired fingerprint before scheduling so an app
                // termination immediately after schedule() does not duplicate it.
                records[row.id] = row; stored = records
                _ = try await manager.schedule(id: id, configuration: configuration(title: row.label, id: id, schedule: schedule))
                registered.append(row.id)
            } catch {
                records.removeValue(forKey: row.id)
                errors[row.id] = "시스템 알람 등록 실패. iPhone 설정 및 권한을 확인하세요."
            }
        }
        stored = records.filter { desired[UUID(uuidString: $0.key) ?? testID] != nil }
        // Only claim registration after the daemon actually reports the UUID.
        let actual = try deviceAlarms()
        registered = registered.filter { UUID(uuidString: $0).map { actual[$0] != nil } ?? false }
        pendingChallenge = rows.contains { $0.active }
        activeIDs = Set(rows.filter { $0.active }.map(\.alarm_id))
        updateForegroundAudio(system: actual)
        if !errors.isEmpty { status = "시스템 알람 동기화 오류: \(errors.count)개" }
        else { status = registered.isEmpty ? "시스템 알람 권한 허용됨" : "기기 알람 \(registered.count)개 등록됨" }
        return response(registered: registered, errors: errors)
    }

    private func response(registered: [String], errors: [String: String]) -> [String: Any] {
        ["authorization": authorization, "registered": registered, "errors": errors]
    }

    func handle(_ request: BridgeRequest) async throws -> [String: Any] {
        switch request.action {
        case "authorize":
            _ = try await authorize()
            return response(registered: [], errors: [:])
        case "sync":
            guard let account = request.account, let rows = request.alarms else { throw NativeError.invalid }
            return try await reconcile(account: account, rows: rows, completed: request.completed ?? [])
        case "clear":
            guard !inFlight else { throw NativeError.busy }
            if authorization == "authorized" {
                for id in try deviceAlarms().keys where id != testID { try manager.cancel(id: id) }
            }
            stored = [:]
            UserDefaults.standard.removeObject(forKey: accountKey)
            pendingChallenge = false; activeIDs = []
            stopForegroundAudio()
            return response(registered: [], errors: [:])
        default: throw NativeError.invalid
        }
    }

    /// When iOS's own stop control was used, keep the pending quiz audible
    /// while the learner uses the native companion. Never run a hidden
    /// indefinite background media loop; AlarmKit handles the closed-app case.
    private func updateForegroundAudio(system: [UUID: Alarm]) {
        guard pendingChallenge, UIApplication.shared.applicationState == .active,
              !activeIDs.contains(where: { system[$0]?.state == .alerting }) else {
            stopForegroundAudio(); return
        }
        if player?.isPlaying == true { return }
        guard let url = Bundle.main.url(forResource: "RecallForgeAlarm", withExtension: "caf") else { return }
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default)
            try session.setActive(true)
            let newPlayer = try AVAudioPlayer(contentsOf: url)
            newPlayer.numberOfLoops = -1
            newPlayer.volume = 1
            newPlayer.prepareToPlay()
            if newPlayer.play() { player = newPlayer }
            else { try? session.setActive(false, options: .notifyOthersOnDeactivation) }
        } catch {
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            status = "앱 내 알람 재생 실패: 오디오 출력 설정을 확인하세요."
        }
    }

    func stopForegroundAudio() {
        guard let player else { return }
        player.stop(); self.player = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    func scheduleTest() async {
        guard !testing, !inFlight else { status = "동기화 중입니다. 잠시 후 테스트를 다시 눌러주세요."; return }
        testing = true; defer { testing = false }
        do {
            guard try await authorize() else { status = "iPhone 설정에서 알람 권한을 허용하세요."; return }
            let existing = try deviceAlarms()
            if existing[testID] != nil { try manager.cancel(id: testID) }
            let when = Date().addingTimeInterval(30)
            _ = try await manager.schedule(id: testID, configuration: configuration(
                title: "RecallForge 30초 테스트", id: testID, schedule: .fixed(when), test: true))
            guard try deviceAlarms()[testID] != nil else { throw NativeError.invalid }
            status = "30초 후 시스템 알람 · 지금 앱을 닫고 화면을 잠그세요."
        } catch { status = "테스트 알람 예약 실패. 권한과 설정을 확인하세요." }
    }

    enum NativeError: LocalizedError {
        case busy, invalid
        var errorDescription: String? {
            switch self {
            case .busy: return "기기 알람 동기화 중입니다. 잠시 후 다시 시도하세요."
            case .invalid: return "기기 알람 요청 형식이 올바르지 않습니다."
            }
        }
    }
}

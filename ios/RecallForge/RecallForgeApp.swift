import SwiftUI
import UIKit
import WebKit

@MainActor
final class PortalModel: ObservableObject {
    static let host = "recallforge-study.duckdns.org"
    static let home = URL(string: "https://recallforge-study.duckdns.org/#alarm")!
    weak var webView: WKWebView?
    @Published var loadError: String?

    func activate() {
        guard let webView else { return }
        let requested = UserDefaults.standard.bool(forKey: "recallforge.openQuiz")
        let script = requested
            ? "location.hash='alarm'; globalThis.RecallAlarm?.refresh(true); true"
            : "globalThis.RecallAlarm?.refresh(true); true"
        webView.evaluateJavaScript(script) { _, error in
            if requested && error == nil { UserDefaults.standard.removeObject(forKey: "recallforge.openQuiz") }
        }
    }

    func reload() {
        loadError = nil
        webView?.load(URLRequest(url: Self.home, cachePolicy: .reloadIgnoringLocalCacheData))
    }
}

@main
struct RecallForgeApp: App {
    @StateObject private var alarms = NativeAlarms()
    @StateObject private var portal = PortalModel()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            VStack(spacing: 0) {
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Label("RecallForge", systemImage: "alarm.fill").font(.headline)
                        Spacer()
                        Button("30초 테스트") { Task { await alarms.scheduleTest() } }
                            .buttonStyle(.borderedProminent)
                            .tint(.orange)
                            .disabled(alarms.testing)
                    }
                    Text(alarms.status).font(.caption).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.horizontal, 16).padding(.vertical, 8)
                .background(.regularMaterial)
                Divider()
                ZStack(alignment: .top) {
                    PortalView(portal: portal, alarms: alarms)
                    if let error = portal.loadError {
                        VStack(spacing: 12) {
                            Text(error).font(.callout).multilineTextAlignment(.center)
                            Button("다시 연결") { portal.reload() }.buttonStyle(.borderedProminent)
                        }
                        .padding(20).frame(maxWidth: .infinity)
                        .background(.regularMaterial).padding()
                    }
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: .recallQuizRequested)) { _ in portal.activate() }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active { portal.activate() }
                else if phase == .background { alarms.stopForegroundAudio() }
            }
        }
    }
}

struct PortalView: UIViewRepresentable {
    let portal: PortalModel
    let alarms: NativeAlarms

    func makeCoordinator() -> Coordinator { Coordinator(portal: portal, alarms: alarms) }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .default() // existing server account, persistent session
        config.userContentController.addScriptMessageHandler(context.coordinator, contentWorld: .page, name: "recallForgeAlarm")
        let web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = context.coordinator
        web.uiDelegate = context.coordinator
        web.allowsBackForwardNavigationGestures = true
        portal.webView = web
        web.load(URLRequest(url: PortalModel.home, cachePolicy: .reloadIgnoringLocalCacheData))
        return web
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {}
    static func dismantleUIView(_ uiView: WKWebView, coordinator: Coordinator) {
        uiView.configuration.userContentController.removeScriptMessageHandler(forName: "recallForgeAlarm", contentWorld: .page)
        uiView.navigationDelegate = nil
        uiView.uiDelegate = nil
    }

    @MainActor
    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandlerWithReply {
        let portal: PortalModel
        let alarms: NativeAlarms
        init(portal: PortalModel, alarms: NativeAlarms) { self.portal = portal; self.alarms = alarms }

        private func trusted(_ url: URL) -> Bool {
            url.scheme == "https" && url.host == PortalModel.host && (url.port == nil || url.port == 443)
        }

        func userContentController(_ userContentController: WKUserContentController,
                                   didReceive message: WKScriptMessage,
                                   replyHandler: @escaping @MainActor @Sendable (Any?, String?) -> Void) {
            let origin = message.frameInfo.securityOrigin
            guard message.name == "recallForgeAlarm", message.frameInfo.isMainFrame,
                  origin.protocol == "https", origin.host == PortalModel.host,
                  (origin.port == 0 || origin.port == 443),
                  JSONSerialization.isValidJSONObject(message.body),
                  let data = try? JSONSerialization.data(withJSONObject: message.body),
                  data.count < 32_768,
                  let request = try? JSONDecoder().decode(BridgeRequest.self, from: data)
            else { replyHandler(nil, "허용되지 않은 알람 요청입니다."); return }
            Task { @MainActor in
                do { replyHandler(try await alarms.handle(request), nil) }
                catch { replyHandler(nil, error.localizedDescription) }
            }
        }

        func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
            if trusted(url) { decisionHandler(.allow); return }
            // Never expose the native scheduling bridge to arbitrary domains.
            if navigationAction.navigationType == .linkActivated, url.scheme == "https" { UIApplication.shared.open(url) }
            decisionHandler(.cancel)
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            portal.loadError = nil; portal.activate()
        }
        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            if (error as NSError).code != NSURLErrorCancelled {
                portal.loadError = "학습 서버에 연결할 수 없습니다. 이미 기기에 등록된 시스템 알람은 유지됩니다."
            }
        }
        func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { portal.reload() }

        private func presenter() -> UIViewController? {
            let scene = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
                .first { $0.activationState == .foregroundActive }
            var top = scene?.windows.first { $0.isKeyWindow }?.rootViewController
            while let presented = top?.presentedViewController { top = presented }
            return top
        }

        func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
            guard let presenter = presenter() else { completionHandler(false); return }
            let alert = UIAlertController(title: "RecallForge", message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "취소", style: .cancel) { _ in completionHandler(false) })
            alert.addAction(UIAlertAction(title: "확인", style: .default) { _ in completionHandler(true) })
            presenter.present(alert, animated: true)
        }
        func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                     initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
            guard let presenter = presenter() else { completionHandler(); return }
            let alert = UIAlertController(title: "RecallForge", message: message, preferredStyle: .alert)
            alert.addAction(UIAlertAction(title: "확인", style: .default) { _ in completionHandler() })
            presenter.present(alert, animated: true)
        }
        func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            if let url = navigationAction.request.url {
                if trusted(url) { webView.load(navigationAction.request) }
                else if url.scheme == "https", navigationAction.navigationType == .linkActivated { UIApplication.shared.open(url) }
            }
            return nil
        }
    }
}

/* Installation only: no account, API or storage access. */
"use strict";
(() => {
  let deferredPrompt = null;
  const displayMode = window.matchMedia("(display-mode: standalone)");
  const root = document.documentElement;
  const dialog = document.getElementById("installDialog");
  const message = document.getElementById("installMessage");
  const instructions = document.getElementById("installInstructions");

  function installed() {
    return displayMode.matches || navigator.standalone === true;
  }
  function updateState() {
    root.classList.toggle("app-installed", installed());
  }
  function platform() {
    const ua = navigator.userAgent || "";
    // iPadOS may report itself as a Mac.
    if (/iPhone|iPad|iPod/i.test(ua) ||
        (/Mac/i.test(ua) && navigator.maxTouchPoints > 1)) return "ios";
    if (/Android/i.test(ua)) return "android";
    return "desktop";
  }
  function showGuide(extra = "") {
    const type = platform();
    message.textContent = extra || (window.isSecureContext
      ? "브라우저에서 홈 화면에 추가하면 독립된 앱 창으로 열립니다."
      : "앱 설치에는 HTTPS로 연결된 서버가 필요합니다.");
    const steps = type === "ios" ? [
      "Safari에서 RecallForge를 엽니다.",
      "공유 버튼(화살표가 위로 향한 사각형)을 누릅니다.",
      "홈 화면에 추가를 선택하고 추가를 누릅니다."
    ] : type === "android" ? [
      "Chrome에서 RecallForge를 엽니다.",
      "오른쪽 위 점 세 개 메뉴를 누릅니다.",
      "앱 설치 또는 홈 화면에 추가를 선택합니다."
    ] : [
      "휴대폰에서 지금 접속 중인 RecallForge 주소를 엽니다.",
      "iPhone은 Safari 공유 메뉴, Android는 Chrome 메뉴에서 홈 화면에 추가를 선택합니다.",
      "PC에서는 지원되는 브라우저의 주소창 설치 메뉴를 사용할 수 있습니다."
    ];
    const list = document.createElement("ol");
    for (const step of steps) {
      const li = document.createElement("li");
      li.textContent = step;
      list.append(li);
    }
    instructions.replaceChildren(list);
    if (!dialog.open) dialog.showModal();
  }

  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    deferredPrompt = event;
  });
  window.addEventListener("appinstalled", () => {
    deferredPrompt = null;
    root.classList.add("app-installed");
    if (dialog.open) dialog.close();
  });
  if (displayMode.addEventListener) displayMode.addEventListener("change", updateState);
  else if (displayMode.addListener) displayMode.addListener(updateState);
  updateState();

  document.addEventListener("click", async event => {
    if (event.target.closest("[data-install-close]")) {
      dialog.close();
      return;
    }
    if (!event.target.closest("[data-install]")) return;
    if (installed()) return;
    if (!deferredPrompt) {
      showGuide();
      return;
    }
    const prompt = deferredPrompt;
    deferredPrompt = null; // browser prompts are single-use
    try {
      await prompt.prompt();
      const choice = await prompt.userChoice;
      if (choice.outcome === "dismissed") return;
    } catch {
      showGuide("자동 설치를 열지 못했습니다. 브라우저 메뉴에서 직접 설치하세요.");
    }
  });
})();

#pragma once

#include <windows.h>
#include <dwmapi.h>
#include <wtsapi32.h>
#include <atomic>
#include <string>
#include <thread>

int PickOnOwnerThread(HWND, HWND, LPCWSTR) noexcept;
extern "C" int WINAPI WbsmActive(HWND) noexcept;
extern "C" int WINAPI WbsmClose() noexcept;

enum class ShareState { selected, connected, handoff, waiting };

namespace wbsm_share_ui {
constexpr wchar_t className[] = L"WBSM.WindowShare";
constexpr DWORD style = WS_CAPTION | WS_SYSMENU | WS_CLIPCHILDREN;
constexpr DWORD extended = WS_EX_TOPMOST | WS_EX_APPWINDOW;

// A switch away from the owner's desktop need not generate a WTS lock.
inline bool onInputDesktop(HWND panel) {
    DWORD thread = GetWindowThreadProcessId(panel, nullptr);
    auto desktop = thread ? GetThreadDesktop(thread) : nullptr;
    BOOL active{};
    return desktop && GetUserObjectInformationW(desktop, UOI_IO, &active, sizeof(active), nullptr)
        && active;
}

struct Panel {
    HWND target;
    LPCWSTR title;
    bool keepSharing;
    std::atomic<bool>& cancelled;
    std::atomic<bool>& ready;
    std::atomic<ShareState>& link;
    std::atomic<HWND>& indicator;
    DWORD pid{}, tid{};
    HWND status{}, choose{}, stop{};
    WNDPROC buttonProc{};
    HFONT font{};
    bool registered{}, localClick{}, selected{}, choosing{};
    ShareState displayed{ShareState::selected};
    int result{-1};

    bool valid() const {
        DWORD owner{};
        return !cancelled && IsWindow(target)
            && GetWindowThreadProcessId(target, &owner) == tid && owner == pid;
    }

    void revoke() {
        cancelled = true;
        ready = false;
        indicator = nullptr;
        WbsmClose();
    }

    static Panel* state(HWND window) {
        return reinterpret_cast<Panel*>(GetWindowLongPtrW(window, GWLP_USERDATA));
    }

    // Gate the button's synchronous BN_CLICKED on its actual input message.
    // Sending WM_COMMAND or BM_CLICK alone must never start a selection.
    static LRESULT CALLBACK button(HWND control, UINT msg, WPARAM wp, LPARAM lp) {
        auto& self = *state(GetParent(control));
        if (msg != WM_LBUTTONUP) return CallWindowProcW(self.buttonProc, control, msg, wp, lp);
        INPUT_MESSAGE_SOURCE source{};
        self.localClick = GetCapture() == control && GetCurrentInputMessageSource(&source)
            && source.originId == IMO_HARDWARE;
        auto value = CallWindowProcW(self.buttonProc, control, msg, wp, lp);
        self.localClick = false;
        return value;
    }

    void pick(HWND window) {
        if (!localClick || choosing || GetForegroundWindow() != window || !valid()) return;
        choosing = true;
        EnableWindow(choose, FALSE);
        SetWindowTextW(status, L"在系统选窗中选择此窗口 / Choose this window in Windows");
        // The STA continues pumping Stop, lock and disconnect events.
        result = PickOnOwnerThread(window, target, title);
    }

    void tick(HWND window) {
        DWORD cloaked{};
        // The waiting owner receives no requests. Still check the original
        // capture item's revocation, window identity and title on every tick.
        if (!valid() || !IsWindowVisible(window) || IsIconic(window)
            || (keepSharing && !onInputDesktop(window))
            || FAILED(DwmGetWindowAttribute(window, DWMWA_CLOAKED, &cloaked, sizeof(cloaked))) || cloaked
            || !IsWindowVisible(stop) || !MonitorFromWindow(stop, MONITOR_DEFAULTTONULL)
            || (result == 1 && (!IsWindowEnabled(stop) || !WbsmActive(target)))
            || !(GetWindowLongPtrW(window, GWL_EXSTYLE) & WS_EX_TOPMOST) || result == 0) {
            DestroyWindow(window);
            return;
        }
        if (!selected && result == 1) {
            ShowWindow(choose, SW_HIDE);
            RECT area{};
            GetClientRect(window, &area);
            RECT box{};
            GetWindowRect(stop, &box);
            MapWindowPoints(nullptr, window, reinterpret_cast<POINT*>(&box), 2);
            if (!SetWindowTextW(stop, L"停止共享 / Stop sharing")
                || !MoveWindow(stop, box.left, box.top, area.right - 2 * box.left,
                               box.bottom - box.top, TRUE)
                || !SetWindowTextW(status, L"已选定，请在 WBSM 中保存 / Selected · Save in WBSM to start")) {
                DestroyWindow(window);
                return;
            }
            selected = true;
            ready = true;
        }
        auto current = link.load();
        if (selected && current != displayed) {
            displayed = current;
            LPCWSTR label = L"已连接，可请求截图 / Connected · Snapshots enabled";
            if (current == ShareState::handoff)
                label = L"已断开，短暂等待重连 / Disconnected · Waiting briefly for WBSM";
            if (current == ShareState::waiting)
                label = L"已断开，暂停截图 / Disconnected · Waiting for WBSM";
            if (!SetWindowTextW(status, label)) DestroyWindow(window);
        }
    }

    static LRESULT CALLBACK dispatch(HWND window, UINT msg, WPARAM wp, LPARAM lp) {
        if (msg == WM_NCCREATE) {
            auto create = reinterpret_cast<CREATESTRUCTW*>(lp);
            SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(create->lpCreateParams));
        }
        auto self = state(window);
        if (!self) return DefWindowProcW(window, msg, wp, lp);
        switch (msg) {
        case WM_COMMAND:
            if (HIWORD(wp) == BN_CLICKED && lp) {
                if (reinterpret_cast<HWND>(lp) == self->stop) DestroyWindow(window);
                else if (reinterpret_cast<HWND>(lp) == self->choose) self->pick(window);
            }
            return 0;
        case WM_TIMER:
            self->tick(window);
            return 0;
        case WM_SYSCOMMAND:
            if ((wp & 0xfff0) == SC_MINIMIZE) return 0;
            break;
        case WM_WTSSESSION_CHANGE:
            if (wp == WTS_SESSION_LOCK || wp == WTS_SESSION_LOGOFF || wp == WTS_SESSION_TERMINATE
                || wp == WTS_CONSOLE_DISCONNECT || wp == WTS_REMOTE_DISCONNECT
                || wp == WTS_SESSION_REMOTE_CONTROL) DestroyWindow(window);
            return 0;
        case WM_POWERBROADCAST:
            if (wp == PBT_APMSUSPEND) DestroyWindow(window);
            return TRUE;
        case WM_QUERYENDSESSION:
        case WM_ENDSESSION:
            DestroyWindow(window);
            return TRUE;
        case WM_DESTROY:
            self->revoke();
            if (self->registered) WTSUnRegisterSessionNotification(window);
            PostQuitMessage(0);
            return 0;
        }
        return DefWindowProcW(window, msg, wp, lp);
    }

    bool show(HWND window, LPCWSTR app, LPCWSTR account) {
        registered = WTSRegisterSessionNotification(window, NOTIFY_FOR_THIS_SESSION) != FALSE;
        MONITORINFO monitor{sizeof(MONITORINFO)};
        if (!registered || !GetMonitorInfoW(MonitorFromWindow(target, MONITOR_DEFAULTTONEAREST),
                                              &monitor)) return false;
        const UINT dpi = GetDpiForWindow(window);
        auto px = [dpi](int n) { return MulDiv(n, dpi, USER_DEFAULT_SCREEN_DPI); };
        const int buttonsY = keepSharing ? 191 : 149;
        RECT bounds{0, 0, px(474), px(buttonsY + 45)};
        if (!AdjustWindowRectExForDpi(&bounds, style, FALSE, extended, dpi)) return false;
        const int width = bounds.right - bounds.left, height = bounds.bottom - bounds.top;
        const auto& work = monitor.rcWork;
        if (!SetWindowPos(window, HWND_TOPMOST, work.right - width - px(12),
                          work.bottom - height - px(12), width, height, SWP_NOACTIVATE)) return false;
        font = CreateFontW(-px(14), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
                           0, 0, CLEARTYPE_QUALITY, 0, L"Segoe UI");
        if (!font) return false;
        auto child = [&](LPCWSTR type, LPCWSTR text, DWORD flags, int x, int y, int w, int h) {
            auto control = CreateWindowExW(0, type, text, WS_VISIBLE | WS_CHILD | flags,
                px(x), px(y), px(w), px(h), window, nullptr, GetModuleHandleW(nullptr), nullptr);
            if (control) SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font), FALSE);
            return control;
        };
        auto row = [&](int y, LPCWSTR label, LPCWSTR value) {
            return child(L"STATIC", label, SS_NOPREFIX, 12, y, 108, 21)
                && child(L"STATIC", value, SS_NOPREFIX | SS_ENDELLIPSIS, 120, y, 342, 21);
        };
        status = child(L"STATIC", L"允许此账号读取截图？ / Allow snapshots for this SSH account?",
                       SS_CENTER, 12, 9, 450, 21);
        LPCWSTR notice = keepSharing
            ? L"WBSM 退出、重启或升级后，本面板会一直等待重连。\r\n"
              L"重连后恢复截图。停止共享、锁屏或关闭此窗口即终止。\r\n"
              L"After exit, restart or update, this panel waits indefinitely for WBSM.\r\n"
              L"Snapshots resume on reconnect. Stop, lock or close to end."
            : L"WBSM 重启或升级后可继续共享，锁屏或注销即停止。\r\n"
              L"WBSM may restart or update. Locking or signing out stops sharing.";
        if (!status || !row(35, L"程序 / App", app) || !row(56, L"窗口 / Window", title)
            || !row(77, L"SSH 账号 / SSH", account)
            || !child(L"STATIC", notice, SS_NOPREFIX, 12, 102, 450, buttonsY - 107)) return false;
        stop = child(L"BUTTON", L"取消 / Cancel", BS_DEFPUSHBUTTON | WS_TABSTOP, 12, buttonsY, 164, 34);
        choose = child(L"BUTTON", L"系统选窗 / Select in Windows", BS_PUSHBUTTON, 185, buttonsY, 277, 34);
        if (!stop || !choose || !SetTimer(window, 1, 150, nullptr)) return false;
        buttonProc = reinterpret_cast<WNDPROC>(SetWindowLongPtrW(
            choose, GWLP_WNDPROC, reinterpret_cast<LONG_PTR>(&button)));
        if (!buttonProc || !valid()) return false;
        ShowWindow(window, SW_SHOWNORMAL);
        SetForegroundWindow(window);
        SetFocus(stop);
        UpdateWindow(window);
        indicator = window;
        return true;
    }
};
} // namespace wbsm_share_ui

inline int RunWindowShare(HWND target, const std::wstring& title, const std::wstring& app,
                          const std::wstring& account, bool keepSharing, std::atomic<bool>& cancelled,
                          std::atomic<bool>& ready, std::atomic<ShareState>& link,
                          std::atomic<HWND>& indicator) {
    using namespace wbsm_share_ui;
    ready = false;
    indicator = nullptr;
    Panel panel{target, title.c_str(), keepSharing, cancelled, ready, link, indicator};
    panel.tid = GetWindowThreadProcessId(target, &panel.pid);
    WNDCLASSW cls{};
    cls.hInstance = GetModuleHandleW(nullptr);
    cls.lpfnWndProc = Panel::dispatch;
    cls.lpszClassName = className;
    cls.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    cls.hbrBackground = GetSysColorBrush(COLOR_BTNFACE);
    if (!panel.tid || !panel.valid() || title.empty() || app.empty() || account.empty()
        || !RegisterClassW(&cls)) {
        panel.revoke();
        return 1;
    }
    auto window = CreateWindowExW(extended, className,
        L"WBSM · 仅此窗口 / Read-only snapshots of this window only", style,
        0, 0, 0, 0, nullptr, nullptr, cls.hInstance, &panel);
    if (window && panel.show(window, app.c_str(), account.c_str())) {
        MSG message{};
        while (GetMessageW(&message, nullptr, 0, 0) > 0) {
            if (message.message == WM_KEYDOWN && message.wParam == VK_ESCAPE) {
                DestroyWindow(window);
                break;
            }
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    if (IsWindow(window)) DestroyWindow(window);
    if (!window) panel.revoke();
    if (panel.font) DeleteObject(panel.font);
    UnregisterClassW(className, cls.hInstance);
    return panel.selected ? 0 : 1;
}

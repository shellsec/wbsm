// Own one Windows-selected item while the user-visible panel remains open.
// No automatic source creation, networking, input control or frame cache.
#include "WindowShareUI.h"
#include <sddl.h>
#include <algorithm>
#include <array>
#include <vector>
#include <string_view>

extern "C" int WINAPI WbsmGrab(HWND, LPCWSTR, BYTE*, UINT, UINT*) noexcept;

namespace {
struct Handle {
    HANDLE value;
    ~Handle() { if (value && value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};
struct Local {
    void* ptr{};
    ~Local() { if (ptr) LocalFree(ptr); }
};

std::wstring logon(HANDLE process) {
    Handle token{};
    if (!OpenProcessToken(process, TOKEN_QUERY, &token.value)) return {};
    DWORD bytes{};
    GetTokenInformation(token.value, TokenLogonSid, nullptr, 0, &bytes);
    if (!bytes || bytes > 65536) return {};
    std::vector<BYTE> info(bytes);
    if (!GetTokenInformation(token.value, TokenLogonSid, info.data(), bytes, &bytes)) return {};
    auto groups = reinterpret_cast<TOKEN_GROUPS*>(info.data());
    LPWSTR sid{};
    if (groups->GroupCount != 1 || !ConvertSidToStringSidW(groups->Groups[0].Sid, &sid)) return {};
    Local owner{sid};
    return sid;
}

std::wstring image(DWORD pid, const std::wstring& sid) {
    DWORD here{}, there{};
    Handle process{OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid)};
    if (!process.value || !ProcessIdToSessionId(GetCurrentProcessId(), &here) || !here
        || !ProcessIdToSessionId(pid, &there) || here != there || logon(process.value) != sid)
        return {};
    std::wstring result(32768, 0);
    auto size = static_cast<DWORD>(result.size());
    if (!QueryFullProcessImageNameW(process.value, 0, result.data(), &size)) return {};
    result.resize(size);
    return result;
}

struct Share {
    HWND target{};
    DWORD parent{};
    std::wstring name, app, account, title, sid, path;
    std::string proof;
    bool keepSharing{};
    std::atomic<bool> cancelled{}, ready{};
    std::atomic<ShareState> state{ShareState::selected};
    std::atomic<HWND> indicator{};

    bool configure() {
        // Private inherited stdin, never an argument or environment variable.
        HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
        if (GetFileType(input) != FILE_TYPE_PIPE) return false;
        std::array<wchar_t, 2048> config{};
        DWORD total{};
        while (total < sizeof(config)) {
            DWORD n{};
            if (!ReadFile(input, reinterpret_cast<BYTE*>(config.data()) + total,
                          static_cast<DWORD>(sizeof(config)) - total, &n, nullptr)) {
                if (GetLastError() == ERROR_BROKEN_PIPE) break;
                return false;
            }
            if (!n) break;
            total += n;
        }
        if (!total || total >= sizeof(config) || total % 2) return false;
        std::wstring_view fields(config.data(), total / 2);
        auto next = [&]() {
            auto end = fields.find(L'\0');
            if (end == std::wstring_view::npos) throw 1;
            std::wstring value(fields.substr(0, end));
            fields.remove_prefix(end + 1);
            return value;
        };
        auto protocol = next();
        keepSharing = protocol == L"WBSM2";
        if (!keepSharing && protocol != L"WBSM1") return false;
        parent = std::stoul(next());
        target = reinterpret_cast<HWND>(std::stoull(next()));
        auto id = next(), key = next();
        if (id.size() != 32 || key.size() != 64 || !fields.size()
            || (id + key).find_first_not_of(L"0123456789abcdef") != std::wstring::npos) return false;
        name = L"\\\\.\\pipe\\wbsm-window-share-" + id;
        for (auto digit : key) proof.push_back(static_cast<char>(digit));
        app = next();
        account = next();
        title = next();
        sid = logon(GetCurrentProcess());
        path = image(parent, sid);
        return !sid.empty() && !path.empty() && fields.empty() && parent && target;
    }

    bool visible() const {
        HWND panel = indicator.load();
        return ready && !cancelled && panel && IsWindowVisible(panel) && !IsIconic(panel)
            && (!keepSharing || wbsm_share_ui::onInputDesktop(panel))
            && WbsmActive(target);
    }

    bool send(HANDLE pipe, const void* data, DWORD bytes, ULONGLONG deadline) const {
        while (!cancelled && GetTickCount64() < deadline) {
            DWORD written{};
            if (!WriteFile(pipe, data, bytes, &written, nullptr)) return false;
            if (written) return written == bytes;
            Sleep(2);
        }
        return false;
    }

    bool receive(HANDLE pipe, std::string& request, ULONGLONG deadline) const {
        char buf[65];
        while (!cancelled && GetTickCount64() < deadline) {
            DWORD count{};
            if (ReadFile(pipe, buf, sizeof(buf), &count, nullptr)) {
                request.assign(buf, count);
                return count > 0;
            }
            if (GetLastError() != ERROR_NO_DATA) return false;
            Sleep(15);
        }
        return false;
    }

    bool frame(HANDLE pipe) const {
        std::vector<BYTE> png(3'750'000);
        UINT size{};
        if (state != ShareState::connected || !visible()
            || !WbsmGrab(target, title.c_str(), png.data(), static_cast<UINT>(png.size()), &size)
            || size > png.size() || !visible()) size = 0;
        auto deadline = GetTickCount64() + 8000;
        if (!send(pipe, &size, sizeof(size), deadline)) return false;
        for (DWORD offset = 0; offset < size;) {
            DWORD part = (size - offset > 32768) ? 32768 : size - offset;
            if (state != ShareState::connected || !visible()
                || !send(pipe, png.data() + offset, part, deadline)) return false;
            offset += part;
        }
        return true;
    }

    bool attach(HANDLE pipe, bool first, ULONGLONG limit) {
        while (!cancelled && GetTickCount64() < limit) {
            if (!ConnectNamedPipe(pipe, nullptr)) {
                auto error = GetLastError();
                if (error == ERROR_PIPE_LISTENING) { Sleep(15); continue; }
                if (error != ERROR_PIPE_CONNECTED) return false;
            }
            ULONG pid{};
            std::string supplied;
            if (!GetNamedPipeClientProcessId(pipe, &pid) || (first && pid != parent)
                || image(pid, sid) != path
                || !receive(pipe, supplied, (std::min)(limit, GetTickCount64() + 3000))
                || supplied != proof || GetTickCount64() >= limit) return false;
            if (first) {
                // Keep cancellation responsive while the user selects a window.
                auto until = GetTickCount64() + 180000;
                while (!cancelled && !ready && GetTickCount64() < until) {
                    if (!PeekNamedPipe(pipe, nullptr, 0, nullptr, nullptr, nullptr)) return false;
                    Sleep(40);
                }
            }
            return visible() && send(pipe, "R", 1, GetTickCount64() + 1000);
        }
        return false;
    }

    void serve() {
        Local sd;
        auto dacl = L"D:P(A;;GA;;;" + sid + L")";
        if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(dacl.c_str(), SDDL_REVISION_1,
                                                                  &sd.ptr, nullptr)) return;
        SECURITY_ATTRIBUTES sa{sizeof(sa), sd.ptr, FALSE};
        Handle pipe{CreateNamedPipeW(name.c_str(), PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_NOWAIT | PIPE_REJECT_REMOTE_CLIENTS,
            1, 131072, 1024, 0, &sa)};
        auto h = pipe.value;
        if (h == INVALID_HANDLE_VALUE || !attach(h, true, GetTickCount64() + 10000)) return;
        std::string request;
        while (!cancelled && receive(h, request, ~0ULL)) {
            if (request == "F" && state == ShareState::connected) {
                if (!frame(h)) return;
                continue;
            }
            if (!visible()) return;
            auto until = GetTickCount64() + 1500;
            if (request == "H" || (request == "K" && keepSharing)) {
                if (state != ShareState::connected) return;
                // Only a completed handoff can leave the original panel waiting.
                // Neither a broken pipe nor reattachment alone enables snapshots.
                bool keep = request == "K";
                state = keep ? ShareState::waiting : ShareState::handoff;
                auto limit = keep ? ~0ULL : GetTickCount64() + 120000;
                if (!send(h, request.data(), 1, until) || !receive(h, request, until) || request != "D"
                    || !DisconnectNamedPipe(h) || !attach(h, false, limit)) return;
                continue;
            }
            if (request == "S") state = ShareState::connected;
            else if (request != "?") return;
            if (!send(h, "Y", 1, until)) return;
        }
    }
};
} // namespace

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) try {
    if (!SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32)) return 1;
    Share session;
    if (!session.configure()) return 1;
    std::thread server([&] {
        try { session.serve(); } catch (...) {}
        session.cancelled = true;
        if (auto panel = session.indicator.load()) PostMessageW(panel, WM_CLOSE, 0, 0);
    });
    int result = 1;
    try {
        result = RunWindowShare(session.target, session.title, session.app, session.account,
            session.keepSharing, session.cancelled, session.ready, session.state, session.indicator);
    } catch (...) {}
    session.cancelled = true;
    server.join();
    return result;
} catch (...) { return 1; }

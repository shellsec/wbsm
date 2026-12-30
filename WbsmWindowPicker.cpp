// In-process, Windows-consented one-frame capture. All exports return 1 on
// success and 0 on cancellation, revocation, mismatch or any other error.
// Call Pick from a local button handler's worker while the owner UI runs.
#include <windows.h>
#include <d3d11.h>
#include <dwmapi.h>
#include <shobjidl_core.h>
#include <wincodec.h>
#include <windows.graphics.capture.interop.h>
#include <windows.graphics.directx.direct3d11.interop.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Graphics.Capture.h>
#include <winrt/Windows.Graphics.DirectX.Direct3D11.h>

#include <atomic>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace {
using namespace winrt::Windows::Graphics::Capture;
using winrt::Windows::Foundation::AsyncStatus;
using winrt::Windows::Graphics::SizeInt32;
using winrt::Windows::Graphics::DirectX::DirectXPixelFormat;
using winrt::Windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;
using Windows::Graphics::DirectX::Direct3D11::IDirect3DDxgiInterfaceAccess;
using winrt::check_hresult;
using winrt::com_ptr;

// Each synchronous call owns its apartment. No thread or frame pool runs idle.
template<class Action>
int run(winrt::apartment_type type, Action action) noexcept try {
    bool ok = false;
    std::thread worker([&] {
        try {
            winrt::init_apartment(type);
            try { ok = action(); } catch (...) {}
            // Python may have no other COM apartment. Do not retain factories
            // that become invalid when the last apartment shuts down.
            winrt::clear_factory_cache();
            winrt::uninit_apartment();
        } catch (...) {}
    });
    worker.join();
    return ok;
} catch (...) { return 0; }

bool same_user(HANDLE process) {
    winrt::handle token;
    if (!OpenProcessToken(process, TOKEN_QUERY, token.put())) return false;
    alignas(TOKEN_USER) BYTE local[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE]{};
    alignas(TOKEN_USER) BYTE other[sizeof(local)]{};
    DWORD bytes{};
    return GetTokenInformation(GetCurrentProcessToken(), TokenUser, local, sizeof(local), &bytes)
        && GetTokenInformation(token.get(), TokenUser, other, sizeof(other), &bytes)
        && EqualSid(reinterpret_cast<TOKEN_USER*>(local)->User.Sid,
                    reinterpret_cast<TOKEN_USER*>(other)->User.Sid);
}

bool visible(HWND hwnd) {
    DWORD cloaked{};
    return hwnd && IsWindow(hwnd) && GetAncestor(hwnd, GA_ROOT) == hwnd
        && IsWindowVisible(hwnd) && !IsIconic(hwnd)
        && SUCCEEDED(DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, &cloaked, sizeof(cloaked)))
        && !cloaked;
}

// Keep COM available for the agile item between the picker STA and grab MTA.
struct KeepApartment {
    CO_MTA_USAGE_COOKIE cookie{};
    KeepApartment() { check_hresult(CoIncrementMTAUsage(&cookie)); }
    ~KeepApartment() { CoDecrementMTAUsage(cookie); }
};

struct Choice {
    KeepApartment apartment;
    HWND window;
    std::wstring title;
    DWORD pid{};
    DWORD tid{};
    winrt::handle process;
    GraphicsCaptureItem item{nullptr};
    std::atomic<bool> closed{false};

    Choice(HWND hwnd, LPCWSTR caption) : window(hwnd), title(caption) {}

    bool identify() {
        tid = GetWindowThreadProcessId(window, &pid);
        DWORD local{}, other{};
        if (!tid || !pid || pid == GetCurrentProcessId()
            || !ProcessIdToSessionId(GetCurrentProcessId(), &local) || !local
            || !ProcessIdToSessionId(pid, &other) || other != local) return false;
        process.attach(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid));
        return process && same_user(process.get()) && matches_window();
    }

    bool matches_window() const {
        DWORD owner{}, affinity{}, status{};
        if (closed || !visible(window) || GetWindowThreadProcessId(window, &owner) != tid
            || owner != pid || !GetExitCodeProcess(process.get(), &status) || status != STILL_ACTIVE
            || !GetWindowDisplayAffinity(window, &affinity) || affinity != WDA_NONE) return false;
        // One extra character distinguishes a longer caption sharing this prefix.
        std::wstring caption(title.size() + 2, L'\0');
        int length = GetWindowTextW(window, caption.data(), static_cast<int>(caption.size()));
        return length == static_cast<int>(title.size()) && caption.compare(0, length, title) == 0;
    }

    bool matches_item(SizeInt32 size) const {
        if (!matches_window() || !item || size.Width < 200 || size.Height < 100
            || size.Width > 8192 || size.Height > 8192 || size.Width * size.Height > 16'777'216)
            return false;
        // Never infer a source from its caption/geometry alone. Older Windows
        // versions unable to return a source HWND must fail closed here.
        auto source = item.try_as<IWindowGraphicsCaptureItemInterop>();
        HWND selected{};
        if (!source || FAILED(source->GetWindow(&selected)) || selected != window
            || item.DisplayName() != std::wstring_view(title) || item.Size() != size) return false;
        if (auto display = item.try_as<IMonitorGraphicsCaptureItemInterop>()) {
            HMONITOR monitor{};
            if (SUCCEEDED(display->GetMonitor(&monitor)) && monitor) return false;
        }
        RECT rect{}, frame{};
        UINT dpi = GetDpiForWindow(window);
        if (!dpi || !GetWindowRect(window, &rect)
            || FAILED(DwmGetWindowAttribute(window, DWMWA_EXTENDED_FRAME_BOUNDS,
                                            &frame, sizeof(frame)))) return false;
        // The worker uses physical pixels. DWM can omit the invisible resize
        // border, and DPI conversion may round each edge by one logical pixel.
        auto close = [&](RECT const& bounds) {
            int tolerance = MulDiv(2, dpi, USER_DEFAULT_SCREEN_DPI);
            return std::abs(bounds.right - bounds.left - size.Width) <= tolerance
                && std::abs(bounds.bottom - bounds.top - size.Height) <= tolerance;
        };
        return close(rect) || close(frame);
    }
};

// Never wait on a picker, a driver or a COM release while holding the state
// lock. Close also invalidates a picker still awaiting its user's decision.
std::mutex state, operation_mutex;
std::atomic<unsigned long long> generation{};

std::shared_ptr<Choice>& selected_item() {
    // The host loads this DLL for the life of the GUI. Release on Closed or
    // WbsmClose, never via a static COM destructor under the DLL loader lock.
    static auto* slot = new std::shared_ptr<Choice>;
    return *slot;
}

unsigned long long revoke(Choice* only = nullptr) {
    std::shared_ptr<Choice> old;
    std::lock_guard guard(state);
    auto& active = selected_item();
    if (only && active.get() != only) return generation;
    old = std::move(active);
    if (old) old->closed = true;
    return ++generation;
}

std::shared_ptr<Choice> lookup(HWND hwnd) {
    std::lock_guard guard(state);
    auto& active = selected_item();
    return active && active->window == hwnd && !active->closed ? active : nullptr;
}

bool pick(HWND parent, HWND window, LPCWSTR title, unsigned long long ticket) {
    DWORD owner{};
    if (!SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        || !GraphicsCaptureSession::IsSupported() || !visible(parent)
        || !GetWindowThreadProcessId(parent, &owner) || owner != GetCurrentProcessId()) return false;
    auto choice = std::make_shared<Choice>(window, title);
    if (!choice->identify()) return false;

    GraphicsCapturePicker picker;
    check_hresult(picker.as<IInitializeWithWindow>()->Initialize(parent));
    if (ticket != generation || GetForegroundWindow() != parent) return false;
    auto request = picker.PickSingleItemAsync();
    auto deadline = GetTickCount64() + 120'000;
    while (request.Status() == AsyncStatus::Started) {
        if (ticket != generation || GetTickCount64() >= deadline || !visible(parent)
            || MsgWaitForMultipleObjectsEx(0, nullptr, 50, QS_ALLINPUT,
                                           MWMO_INPUTAVAILABLE) == WAIT_FAILED) {
            request.Cancel();
            return false;
        }
        MSG message{};
        while (PeekMessageW(&message, nullptr, 0, 0, PM_REMOVE)) {
            if (message.message == WM_QUIT) {
                PostQuitMessage(static_cast<int>(message.wParam));
                request.Cancel();
                return false;
            }
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    if (request.Status() != AsyncStatus::Completed || ticket != generation) return false;
    choice->item = request.GetResults();
    if (!choice->item) return false;
    choice->item.Closed([weak = std::weak_ptr(choice)](auto const&, auto const&) {
        if (auto current = weak.lock()) {
            current->closed = true;
            revoke(current.get());
        }
    });
    if (!visible(parent) || !choice->matches_item(choice->item.Size())) return false;
    std::lock_guard guard(state);
    if (ticket != generation || choice->closed) return false;
    selected_item() = choice;
    return true;
}

struct Device {
    com_ptr<ID3D11Device> native;
    com_ptr<ID3D11DeviceContext> context;
    IDirect3DDevice wrapped{nullptr};

    Device() {
        for (auto kind : {D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_WARP}) {
            HRESULT hr = D3D11CreateDevice(nullptr, kind, nullptr, D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                nullptr, 0, D3D11_SDK_VERSION, native.put(), nullptr, context.put());
            if (SUCCEEDED(hr)) break;
            if (kind == D3D_DRIVER_TYPE_WARP || hr == E_ACCESSDENIED) check_hresult(hr);
        }
        com_ptr<IInspectable> inspectable;
        check_hresult(CreateDirect3D11DeviceFromDXGIDevice(native.as<IDXGIDevice>().get(),
                                                           inspectable.put()));
        wrapped = inspectable.as<IDirect3DDevice>();
    }
};

template<class T> struct ScopedClose {
    T value;
    ~ScopedClose() {
        try { if (value) value.Close(); } catch (...) {}
    }
};

// Release the frame, session and pool before reading back or encoding the copy.
com_ptr<ID3D11Texture2D> single_frame(Choice const& choice, Device const& device,
                                     SizeInt32 size, ULONGLONG deadline) {
    ScopedClose pool{Direct3D11CaptureFramePool::CreateFreeThreaded(
        device.wrapped, DirectXPixelFormat::B8G8R8A8UIntNormalized, 1, size)};
    ScopedClose session{pool.value.CreateCaptureSession(choice.item)};
    if (auto cursor = session.value.try_as<IGraphicsCaptureSession2>())
        cursor.IsCursorCaptureEnabled(false);
    if (auto secondary = session.value.try_as<IGraphicsCaptureSession6>())
        secondary.IncludeSecondaryWindows(false);
    if (!choice.matches_item(size) || GetTickCount64() >= deadline) return {};
    session.value.StartCapture();
    ScopedClose frame{Direct3D11CaptureFrame{nullptr}};
    while (!choice.closed && GetTickCount64() < deadline) {
        frame.value = pool.value.TryGetNextFrame();
        if (frame.value) break;
        Sleep(10);
    }
    if (!frame.value || frame.value.ContentSize() != size || !choice.matches_item(size)) return {};
    auto access = frame.value.Surface().as<IDirect3DDxgiInterfaceAccess>();
    com_ptr<ID3D11Texture2D> source, copy;
    check_hresult(access->GetInterface(IID_PPV_ARGS(source.put())));
    D3D11_TEXTURE2D_DESC desc{};
    source->GetDesc(&desc);
    if (desc.Width != static_cast<UINT>(size.Width) || desc.Height != static_cast<UINT>(size.Height)
        || desc.Format != DXGI_FORMAT_B8G8R8A8_UNORM || desc.MipLevels != 1
        || desc.ArraySize != 1 || desc.SampleDesc.Count != 1) return {};
    desc.Usage = D3D11_USAGE_STAGING;
    desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    desc.BindFlags = desc.MiscFlags = 0;
    check_hresult(device.native->CreateTexture2D(&desc, nullptr, copy.put()));
    device.context->CopyResource(copy.get(), source.get());
    device.context->Flush();
    return copy;
}

std::vector<BYTE> encode(D3D11_MAPPED_SUBRESOURCE const& map, UINT width, UINT height, UINT cap) {
    auto* pixels = static_cast<BYTE*>(map.pData);
    if (!pixels || map.RowPitch < width * 4 || map.RowPitch > 65'536) return {};
    // Require visible detail inside the window, excluding title bar and edges.
    bool detail = false;
    int first = -1;
    for (UINT y = height / 5; !detail && y < height * 9 / 10; ++y) {
        auto* row = pixels + y * map.RowPitch;
        for (UINT x = width / 8; x < width * 7 / 8; ++x) {
            auto* b = row + 4 * x;
            if (b[3] != 255) continue;
            int rgb = b[0] | (b[1] << 8) | (b[2] << 16);
            if (first < 0) first = rgb;
            if (rgb != first) { detail = true; break; }
        }
    }
    if (!detail) return {};

    com_ptr<IStream> stream;
    check_hresult(CreateStreamOnHGlobal(nullptr, TRUE, stream.put()));
    com_ptr<IWICBitmapEncoder> encoder;
    check_hresult(CoCreateInstance(CLSID_WICPngEncoder, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_PPV_ARGS(encoder.put())));
    check_hresult(encoder->Initialize(stream.get(), WICBitmapEncoderNoCache));
    com_ptr<IWICBitmapFrameEncode> frame;
    check_hresult(encoder->CreateNewFrame(frame.put(), nullptr));
    check_hresult(frame->Initialize(nullptr));
    check_hresult(frame->SetSize(width, height));
    WICPixelFormatGUID format = GUID_WICPixelFormat32bppBGRA;
    check_hresult(frame->SetPixelFormat(&format));
    if (format != GUID_WICPixelFormat32bppBGRA) return {};
    check_hresult(frame->WritePixels(height, map.RowPitch, height * map.RowPitch, pixels));
    check_hresult(frame->Commit());
    check_hresult(encoder->Commit());
    STATSTG stat{};
    check_hresult(stream->Stat(&stat, STATFLAG_NONAME));
    if (!stat.cbSize.QuadPart || stat.cbSize.QuadPart > cap) return {};
    std::vector<BYTE> png(stat.cbSize.LowPart);
    check_hresult(stream->Seek({}, STREAM_SEEK_SET, nullptr));
    ULONG read{};
    check_hresult(stream->Read(png.data(), stat.cbSize.LowPart, &read));
    if (read != png.size()) return {};
    return png;
}

bool grab(Choice const& choice, BYTE* buffer, UINT cap, UINT* written) {
    auto deadline = GetTickCount64() + 8'000;
    if (!SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        || !GraphicsCaptureSession::IsSupported()) return false;
    auto size = choice.item.Size();
    if (!choice.matches_item(size)) return false;
    Device device;
    auto copy = single_frame(choice, device, size, deadline);
    if (!copy) return false;
    D3D11_MAPPED_SUBRESOURCE map{};
    for (;;) {
        if (choice.closed || GetTickCount64() >= deadline) return false;
        HRESULT hr = device.context->Map(copy.get(), 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &map);
        if (hr != DXGI_ERROR_WAS_STILL_DRAWING) { check_hresult(hr); break; }
        Sleep(10);
    }
    struct Unmap {
        ID3D11DeviceContext* context;
        ID3D11Texture2D* texture;
        ~Unmap() { context->Unmap(texture, 0); }
    } unmap{device.context.get(), copy.get()};
    auto png = encode(map, size.Width, size.Height, cap);
    if (png.empty() || !choice.matches_item(size)) return false;
    std::lock_guard guard(state);
    if (selected_item().get() != &choice || choice.closed || GetTickCount64() >= deadline) return false;
    memcpy(buffer, png.data(), png.size());
    *written = static_cast<UINT>(png.size());
    return true;
}
} // namespace

#define EXPORT extern "C" __declspec(dllexport) int WINAPI

// A readiness probe only. Exact HWND support can only be checked on a chosen item.
EXPORT WbsmSupported() noexcept {
    return run(winrt::apartment_type::multi_threaded, [] {
        return GraphicsCaptureSession::IsSupported() && Device{}.wrapped != nullptr;
    });
}

EXPORT WbsmPick(HWND parent, HWND expected, LPCWSTR expectedTitle) noexcept try {
    std::unique_lock guard(operation_mutex, std::try_to_lock);
    if (!guard || !parent || !expected || !expectedTitle || !*expectedTitle
        || wcsnlen(expectedTitle, 32768) >= 32768) return 0;
    auto ticket = revoke();
    return run(winrt::apartment_type::single_threaded,
               [=] { return pick(parent, expected, expectedTitle, ticket); });
} catch (...) { return 0; }

// The standalone companion owns its own STA and its own message pump.
// Start the Windows dialog on the same thread as its visible owner.
int PickOnOwnerThread(HWND parent, HWND expected, LPCWSTR title) noexcept try {
    if (!parent || !expected || !title || !*title ||
        GetWindowThreadProcessId(parent, nullptr) != GetCurrentThreadId()) return 0;
    std::unique_lock guard(operation_mutex, std::try_to_lock);
    if (!guard) return 0;
    winrt::init_apartment(winrt::apartment_type::single_threaded);
    bool ok = false;
    try { ok = pick(parent, expected, title, revoke()); } catch (...) {}
    winrt::clear_factory_cache();
    winrt::uninit_apartment();
    return ok ? 1 : 0;
} catch (...) { return 0; }

EXPORT WbsmActive(HWND expected) noexcept try {
    auto choice = lookup(expected);
    return choice && choice->matches_window() && !choice->closed;
} catch (...) { return 0; }

EXPORT WbsmGrab(HWND expected, LPCWSTR expectedTitle, BYTE* buffer, UINT cap, UINT* size) noexcept try {
    if (!size) return 0;
    *size = 0;
    std::unique_lock guard(operation_mutex, std::try_to_lock);
    if (!guard || !expectedTitle || !buffer || !cap) return 0;
    auto choice = lookup(expected);
    if (!choice || choice->title != expectedTitle) return 0;
    return run(winrt::apartment_type::multi_threaded,
               [&] { return grab(*choice, buffer, cap, size); });
} catch (...) { return 0; }

EXPORT WbsmClose() noexcept try {
    revoke();
    return 1;
} catch (...) { return 0; }

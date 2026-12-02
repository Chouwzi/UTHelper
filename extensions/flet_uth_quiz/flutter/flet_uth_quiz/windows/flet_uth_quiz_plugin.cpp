#include "flet_uth_quiz_plugin.h"

#include <commctrl.h>
#include <dwmapi.h>
#include <windowsx.h>

#include "windows_frame_hit_test.h"

namespace flet_uth_quiz {

namespace {

constexpr UINT_PTR kRootSubclassId = 0x55544831;   // "UTH1"
constexpr UINT_PTR kChildSubclassId = 0x55544832;  // "UTH2"

using GetDpiForWindowProc = UINT(WINAPI*)(HWND);
using GetSystemMetricsForDpiProc = int(WINAPI*)(int, UINT);

UINT QueryWindowDpi(HWND hwnd) {
  static auto get_dpi_for_window = []() -> GetDpiForWindowProc {
    HMODULE user32 = ::GetModuleHandleW(L"user32.dll");
    if (!user32) {
      return nullptr;
    }
    return reinterpret_cast<GetDpiForWindowProc>(
        ::GetProcAddress(user32, "GetDpiForWindow"));
  }();
  if (get_dpi_for_window && hwnd) {
    const UINT dpi = get_dpi_for_window(hwnd);
    if (dpi > 0) {
      return dpi;
    }
  }
  return USER_DEFAULT_SCREEN_DPI;
}

int QuerySystemMetricsForDpi(int index, UINT dpi) {
  static auto get_metrics_for_dpi = []() -> GetSystemMetricsForDpiProc {
    HMODULE user32 = ::GetModuleHandleW(L"user32.dll");
    if (!user32) {
      return nullptr;
    }
    return reinterpret_cast<GetSystemMetricsForDpiProc>(
        ::GetProcAddress(user32, "GetSystemMetricsForDpi"));
  }();
  if (get_metrics_for_dpi) {
    return get_metrics_for_dpi(index, dpi);
  }
  return ::GetSystemMetrics(index);
}

// Returns true when the top-level window uses a custom hidden title bar
// (window_manager's TitleBarStyle.hidden) while still retaining a standard
// resizable overlapped frame (not minimized and not borderless fullscreen).
bool IsHiddenTitleBarWindow(HWND root_hwnd) {
  if (!root_hwnd || !::IsWindow(root_hwnd) || ::IsIconic(root_hwnd)) {
    return false;
  }
  const LONG_PTR style = ::GetWindowLongPtrW(root_hwnd, GWL_STYLE);
  if ((style & WS_CHILD) != 0) {
    return false;
  }
  if ((style & WS_CAPTION) != WS_CAPTION || (style & WS_THICKFRAME) == 0) {
    return false;
  }

  RECT wr{};
  RECT cr{};
  if (!::GetWindowRect(root_hwnd, &wr) || !::GetClientRect(root_hwnd, &cr)) {
    return false;
  }
  if (cr.right <= cr.left || cr.bottom <= cr.top) {
    return false;
  }
  POINT client_origin{0, 0};
  if (!::ClientToScreen(root_hwnd, &client_origin)) {
    return false;
  }

  const UINT dpi = QueryWindowDpi(root_hwnd);
  const int caption_h = QuerySystemMetricsForDpi(SM_CYCAPTION, dpi);
  const int top_inset = client_origin.y - wr.top;
  return top_inset < caption_h;
}

int ComputeRootHeaderHit(HWND root_hwnd, LPARAM lparam) {
  if (!IsHiddenTitleBarWindow(root_hwnd)) {
    return kHitNone;
  }

  RECT cr{};
  if (!::GetClientRect(root_hwnd, &cr)) {
    return kHitNone;
  }
  POINT client_origin{0, 0};
  if (!::ClientToScreen(root_hwnd, &client_origin)) {
    return kHitNone;
  }

  const int screen_x = GET_X_LPARAM(lparam);
  const int screen_y = GET_Y_LPARAM(lparam);
  const int local_x = screen_x - client_origin.x;
  const int local_y = screen_y - client_origin.y;
  const int client_w = cr.right - cr.left;
  const int client_h = cr.bottom - cr.top;

  const LONG_PTR style = ::GetWindowLongPtrW(root_hwnd, GWL_STYLE);
  const bool is_maximized = ::IsZoomed(root_hwnd) != FALSE;
  const bool is_resizable = (style & WS_THICKFRAME) != 0;
  const bool is_maximizable = (style & WS_MAXIMIZEBOX) != 0;
  const UINT dpi = QueryWindowDpi(root_hwnd);

  return ComputeCustomHeaderHitTest(local_x, local_y, client_w, client_h, dpi,
                                    is_maximized, is_resizable, is_maximizable);
}

void ForwardNonClientMouseToChild(HWND child_hwnd,
                                  UINT client_msg,
                                  WPARAM keys,
                                  LPARAM screen_lparam) {
  if (!child_hwnd || !::IsWindow(child_hwnd)) {
    return;
  }
  POINT pt{GET_X_LPARAM(screen_lparam), GET_Y_LPARAM(screen_lparam)};
  if (!::ScreenToClient(child_hwnd, &pt)) {
    return;
  }
  ::SendMessageW(child_hwnd, client_msg, keys,
                 MAKELPARAM(static_cast<short>(pt.x), static_cast<short>(pt.y)));
}

void AdjustMaximizedWorkArea(HWND hwnd, const RECT& proposed, RECT* out_rect) {
  if (!out_rect) {
    return;
  }
  HMONITOR monitor = ::MonitorFromRect(&proposed, MONITOR_DEFAULTTONEAREST);
  if (!monitor) {
    monitor = ::MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
  }
  MONITORINFO mi{};
  mi.cbSize = sizeof(mi);
  if (monitor && ::GetMonitorInfoW(monitor, &mi)) {
    *out_rect = mi.rcWork;
  }
}

}  // namespace

struct NativeFrameSubclassState {
  HWND root_hwnd = nullptr;
  HWND child_hwnd = nullptr;
  bool root_installed = false;
  bool child_installed = false;
  bool hidden_titlebar_active = false;
  bool max_btn_tracking_leave = false;
};

namespace {

LRESULT CALLBACK ChildViewSubclassProc(HWND hwnd,
                                       UINT message,
                                       WPARAM wparam,
                                       LPARAM lparam,
                                       UINT_PTR subclass_id,
                                       DWORD_PTR ref_data) {
  auto* state = reinterpret_cast<NativeFrameSubclassState*>(ref_data);
  if (message == WM_NCHITTEST && state && state->root_hwnd) {
    const int hit = ComputeRootHeaderHit(state->root_hwnd, lparam);
    if (hit != kHitNone) {
      // Delegate header hit-testing to the top-level HWND so Windows runs the
      // native caption drag, DragFromMaximize, Aero Snap, double-click, and
      // Windows 11 Snap Layouts (HTMAXBUTTON) pipelines directly.
      return HTTRANSPARENT;
    }
  } else if (message == WM_NCDESTROY) {
    if (state) {
      state->child_installed = false;
      state->child_hwnd = nullptr;
    }
    ::RemoveWindowSubclass(hwnd, ChildViewSubclassProc, subclass_id);
  }
  return ::DefSubclassProc(hwnd, message, wparam, lparam);
}

LRESULT CALLBACK RootWindowSubclassProc(HWND hwnd,
                                        UINT message,
                                        WPARAM wparam,
                                        LPARAM lparam,
                                        UINT_PTR subclass_id,
                                        DWORD_PTR ref_data) {
  auto* state = reinterpret_cast<NativeFrameSubclassState*>(ref_data);
  if (!state) {
    return ::DefSubclassProc(hwnd, message, wparam, lparam);
  }

  switch (message) {
    case WM_NCCALCSIZE: {
      // Once window_manager switches the window into TitleBarStyle.hidden,
      // route WM_NCCALCSIZE through DefWindowProcW so Windows keeps accurate
      // DPI-scaled sizing frame metrics for Aero Snap / Win+Arrow transitions,
      // while removing only the top caption band (or fitting rcWork when
      // maximized).
      const bool hidden =
          state->hidden_titlebar_active || IsHiddenTitleBarWindow(hwnd);
      if (hidden && (::GetWindowLongPtrW(hwnd, GWL_STYLE) & WS_THICKFRAME)) {
        state->hidden_titlebar_active = true;
        if (!wparam) {
          auto* proposed_rect = reinterpret_cast<RECT*>(lparam);
          if (proposed_rect) {
            const RECT original = *proposed_rect;
            const LRESULT res = ::DefWindowProcW(hwnd, message, wparam, lparam);
            if (::IsZoomed(hwnd)) {
              AdjustMaximizedWorkArea(hwnd, original, proposed_rect);
            } else {
              proposed_rect->top = original.top;
            }
            return res;
          }
        } else {
          auto* params = reinterpret_cast<NCCALCSIZE_PARAMS*>(lparam);
          if (params) {
            const RECT original = params->rgrc[0];
            const LRESULT res = ::DefWindowProcW(hwnd, message, wparam, lparam);
            if (::IsZoomed(hwnd)) {
              AdjustMaximizedWorkArea(hwnd, original, &params->rgrc[0]);
            } else {
              params->rgrc[0].top = original.top;
            }
            return res;
          }
        }
      }
      const LRESULT res = ::DefSubclassProc(hwnd, message, wparam, lparam);
      if (IsHiddenTitleBarWindow(hwnd)) {
        state->hidden_titlebar_active = true;
      }
      return res;
    }

    case WM_NCHITTEST: {
      const LRESULT base_hit = ::DefSubclassProc(hwnd, message, wparam, lparam);
      if (base_hit != HTCLIENT) {
        return base_hit;
      }
      const int header_hit = ComputeRootHeaderHit(hwnd, lparam);
      if (header_hit != kHitNone) {
        return static_cast<LRESULT>(header_hit);
      }
      return base_hit;
    }

    case WM_NCMOUSEMOVE: {
      if (wparam == HTMAXBUTTON && state->child_hwnd) {
        if (!state->max_btn_tracking_leave) {
          TRACKMOUSEEVENT tme{};
          tme.cbSize = sizeof(tme);
          tme.dwFlags = TME_LEAVE | TME_NONCLIENT;
          tme.hwndTrack = hwnd;
          state->max_btn_tracking_leave = ::TrackMouseEvent(&tme) != FALSE;
        }
        ForwardNonClientMouseToChild(state->child_hwnd, WM_MOUSEMOVE, 0,
                                     lparam);
        return 0;
      }
      break;
    }

    case WM_NCMOUSELEAVE: {
      if (state->max_btn_tracking_leave) {
        state->max_btn_tracking_leave = false;
        if (state->child_hwnd && ::IsWindow(state->child_hwnd) &&
            ::GetCapture() != state->child_hwnd) {
          ::SendMessageW(state->child_hwnd, WM_MOUSELEAVE, 0, 0);
        }
      }
      break;
    }

    case WM_NCLBUTTONDOWN:
    case WM_NCLBUTTONDBLCLK: {
      if (wparam == HTMAXBUTTON && state->child_hwnd) {
        // Forward to Flutter's custom maximize IconButton instead of letting
        // DefWindowProc paint a classic caption button.
        ForwardNonClientMouseToChild(state->child_hwnd, WM_LBUTTONDOWN,
                                     MK_LBUTTON, lparam);
        return 0;
      }
      break;
    }

    case WM_NCLBUTTONUP: {
      if (wparam == HTMAXBUTTON && state->child_hwnd) {
        ForwardNonClientMouseToChild(state->child_hwnd, WM_LBUTTONUP, 0,
                                     lparam);
        return 0;
      }
      break;
    }

    case WM_NCACTIVATE: {
      if (state->hidden_titlebar_active || IsHiddenTitleBarWindow(hwnd)) {
        // Keep DWM activation state intact without painting a classic caption,
        // while still letting window_manager emit focus/blur events to Dart.
        const LRESULT def_res = ::DefWindowProcW(hwnd, message, wparam, -1);
        ::DefSubclassProc(hwnd, message, wparam, lparam);
        return def_res;
      }
      break;
    }

    case WM_MOVING:
    case WM_EXITSIZEMOVE: {
      ::DefSubclassProc(hwnd, message, wparam, lparam);
      return ::DefWindowProcW(hwnd, message, wparam, lparam);
    }

    case WM_SYSCOMMAND: {
      // Defense-in-depth for window_manager 0.5.2's StartDragging() which sends
      // SC_MOVE | HTCAPTION with lParam == 0 instead of screen cursor coords.
      if ((wparam & 0xFFF0) == SC_MOVE && (wparam & 0x0F) == HTCAPTION &&
          lparam == 0) {
        POINT cursor{};
        if (::GetCursorPos(&cursor)) {
          lparam = MAKELPARAM(static_cast<short>(cursor.x),
                              static_cast<short>(cursor.y));
        }
      }
      break;
    }

    case WM_NCDESTROY: {
      state->root_installed = false;
      state->root_hwnd = nullptr;
      ::RemoveWindowSubclass(hwnd, RootWindowSubclassProc, subclass_id);
      break;
    }

    default:
      break;
  }

  return ::DefSubclassProc(hwnd, message, wparam, lparam);
}

}  // namespace

// static
void FletUthQuizPlugin::RegisterWithRegistrar(
    flutter::PluginRegistrarWindows* registrar) {
  auto plugin = std::make_unique<FletUthQuizPlugin>(registrar);
  registrar->AddPlugin(std::move(plugin));
}

FletUthQuizPlugin::FletUthQuizPlugin(flutter::PluginRegistrarWindows* registrar)
    : registrar_(registrar) {
  if (registrar_) {
    // RegisterPlugins() runs before Win32Window::SetChildContent() parents
    // FLUTTERVIEW to the top-level HWND, so install the Win32 subclasses lazily
    // on the first top-level window message once both HWNDs are attached.
    window_proc_id_ = registrar_->RegisterTopLevelWindowProcDelegate(
        [this](HWND hwnd, UINT /*message*/, WPARAM /*wparam*/,
               LPARAM /*lparam*/) -> std::optional<LRESULT> {
          if (hwnd && (!frame_state_ || !frame_state_->root_installed ||
                       !frame_state_->child_installed)) {
            EnsureFrameSubclassInstalled(hwnd);
          }
          return std::nullopt;
        });
  }
}

FletUthQuizPlugin::~FletUthQuizPlugin() {
  if (registrar_ && window_proc_id_ >= 0) {
    registrar_->UnregisterTopLevelWindowProcDelegate(window_proc_id_);
    window_proc_id_ = -1;
  }
  DetachFrameSubclass();
}

void FletUthQuizPlugin::EnsureFrameSubclassInstalled(HWND root_hwnd) {
  if (!registrar_ || !registrar_->GetView() || !root_hwnd ||
      !::IsWindow(root_hwnd)) {
    return;
  }
  HWND child_hwnd = registrar_->GetView()->GetNativeWindow();
  if (!child_hwnd || !::IsWindow(child_hwnd) || child_hwnd == root_hwnd) {
    return;
  }
  if (::GetAncestor(child_hwnd, GA_ROOT) != root_hwnd) {
    return;
  }

  if (!frame_state_) {
    frame_state_ = std::make_unique<NativeFrameSubclassState>();
  }
  frame_state_->root_hwnd = root_hwnd;
  frame_state_->child_hwnd = child_hwnd;
  frame_state_->hidden_titlebar_active =
      frame_state_->hidden_titlebar_active || IsHiddenTitleBarWindow(root_hwnd);

  if (!frame_state_->root_installed &&
      ::SetWindowSubclass(root_hwnd, RootWindowSubclassProc, kRootSubclassId,
                          reinterpret_cast<DWORD_PTR>(frame_state_.get()))) {
    frame_state_->root_installed = true;
  }
  if (!frame_state_->child_installed &&
      ::SetWindowSubclass(child_hwnd, ChildViewSubclassProc, kChildSubclassId,
                          reinterpret_cast<DWORD_PTR>(frame_state_.get()))) {
    frame_state_->child_installed = true;
  }
}

void FletUthQuizPlugin::DetachFrameSubclass() {
  if (!frame_state_) {
    return;
  }
  if (frame_state_->child_installed && frame_state_->child_hwnd &&
      ::IsWindow(frame_state_->child_hwnd)) {
    ::RemoveWindowSubclass(frame_state_->child_hwnd, ChildViewSubclassProc,
                           kChildSubclassId);
    frame_state_->child_installed = false;
  }
  if (frame_state_->root_installed && frame_state_->root_hwnd &&
      ::IsWindow(frame_state_->root_hwnd)) {
    ::RemoveWindowSubclass(frame_state_->root_hwnd, RootWindowSubclassProc,
                           kRootSubclassId);
    frame_state_->root_installed = false;
  }
  frame_state_.reset();
}

}  // namespace flet_uth_quiz

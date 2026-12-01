#ifndef FLET_UTH_QUIZ_WINDOWS_FRAME_HIT_TEST_H_
#define FLET_UTH_QUIZ_WINDOWS_FRAME_HIT_TEST_H_

#include <algorithm>
#include <cmath>

namespace flet_uth_quiz {

// Geometry constants synchronized with
// src/gui/components/desktop_window_header.py (34 DIP header, 42 DIP buttons).
inline constexpr int kHeaderHeightDip = 34;
inline constexpr int kCaptionButtonWidthDip = 42;
inline constexpr int kTopResizeBorderDip = 5;
inline constexpr int kTopResizeCornerDip = 10;

// Win32 WM_NCHITTEST constants duplicated as typed ints so the geometry
// function remains header-only and cleanly testable without pulling windows.h.
inline constexpr int kHitNone = 0;
inline constexpr int kHitCaption = 2;
inline constexpr int kHitMaxButton = 9;
inline constexpr int kHitTop = 12;
inline constexpr int kHitTopLeft = 13;
inline constexpr int kHitTopRight = 14;

inline int ScaleDip(int dip, unsigned int dpi) {
  const double scale = (dpi > 0U) ? (static_cast<double>(dpi) / 96.0) : 1.0;
  return static_cast<int>(std::lround(static_cast<double>(dip) * scale));
}

// Computes the non-client hit-test result for a point inside UTHelper's custom
// hidden-title-bar header strip. Returns kHitNone (0) when the point should
// remain HTCLIENT for Flutter (close/minimize buttons or main content area).
inline int ComputeCustomHeaderHitTest(int local_x,
                                      int local_y,
                                      int client_width,
                                      int client_height,
                                      unsigned int dpi,
                                      bool is_maximized,
                                      bool is_resizable,
                                      bool is_maximizable) {
  if (client_width <= 0 || client_height <= 0) {
    return kHitNone;
  }
  const int header_h = (std::max)(1, ScaleDip(kHeaderHeightDip, dpi));
  if (local_x < 0 || local_x >= client_width || local_y < 0 ||
      local_y >= header_h) {
    return kHitNone;
  }

  // When restored, keep a thin native top resize border along the top edge so
  // vertical resizing and top-corner dragging match standard Win32 windows.
  if (!is_maximized && is_resizable) {
    const int top_border = (std::max)(4, ScaleDip(kTopResizeBorderDip, dpi));
    if (local_y < top_border) {
      const int corner_w = (std::max)(8, ScaleDip(kTopResizeCornerDip, dpi));
      if (local_x < corner_w) {
        return kHitTopLeft;
      }
      if (local_x >= client_width - corner_w) {
        return kHitTopRight;
      }
      return kHitTop;
    }
  }

  const int btn_w = (std::max)(1, ScaleDip(kCaptionButtonWidthDip, dpi));
  // Close button occupies [client_width - btn_w, client_width): keep HTCLIENT
  // so Flutter's rotating hover animation and click handler stay intact.
  const int close_left = client_width - btn_w;
  if (local_x >= close_left) {
    return kHitNone;
  }

  if (is_maximizable) {
    // Maximize/restore button: return HTMAXBUTTON so Windows 11 Snap Layouts
    // flyout activates on hover while clicks are forwarded to Flutter.
    const int max_left = client_width - 2 * btn_w;
    if (local_x >= max_left) {
      return kHitMaxButton;
    }
    // Minimize button occupies [client_width - 3 * btn_w, max_left): keep
    // HTCLIENT so Flutter handles its tooltip, hover, and click.
    const int min_left = client_width - 3 * btn_w;
    if (local_x >= min_left) {
      return kHitNone;
    }
    return kHitCaption;
  }

  // Non-maximizable header layout has 2 buttons (minimize + close).
  const int min_left = client_width - 2 * btn_w;
  if (local_x >= min_left) {
    return kHitNone;
  }
  return kHitCaption;
}

}  // namespace flet_uth_quiz

#endif  // FLET_UTH_QUIZ_WINDOWS_FRAME_HIT_TEST_H_

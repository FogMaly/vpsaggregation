//! Windows 11 native frameless window polish:
//! - Immersive dark DWM frame (zero white flash on startup/resize)
//! - Native Win11 rounded corners (`DWMWCP_ROUND`) and native drop shadow (`DwmExtendFrameIntoClientArea`)
//! - Native Win11 Snap Layout flyout when hovering over the custom Maximize button (`WM_NCHITTEST -> HTMAXBUTTON`)

#[cfg(target_os = "windows")]
mod imp {
    use raw_window_handle::{HasWindowHandle, RawWindowHandle};
    use std::sync::atomic::{AtomicI32, Ordering};
    use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, RECT, WPARAM};
    use windows::Win32::Graphics::Dwm::{
        DwmExtendFrameIntoClientArea, DwmSetWindowAttribute, DWMWA_USE_IMMERSIVE_DARK_MODE,
        DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND,
    };
    use windows::Win32::Graphics::Gdi::ScreenToClient;
    use windows::Win32::UI::Controls::MARGINS;
    use windows::Win32::UI::Shell::{DefSubclassProc, SetWindowSubclass};
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClientRect, GetWindowLongPtrW, IsZoomed, SetWindowLongPtrW, ShowWindow, GWL_STYLE,
        HTMAXBUTTON, SW_MAXIMIZE, SW_RESTORE, WM_NCHITTEST, WM_NCLBUTTONDOWN, WM_NCLBUTTONUP,
        WS_MAXIMIZEBOX, WS_MINIMIZEBOX,
    };

    const SUBCLASS_ID: usize = 0xF06A_5001;

    // Physical client-pixel bounding box of the custom Maximize button (updated on resize/DPI change).
    static MAX_BTN_LEFT: AtomicI32 = AtomicI32::new(0);
    static MAX_BTN_TOP: AtomicI32 = AtomicI32::new(0);
    static MAX_BTN_RIGHT: AtomicI32 = AtomicI32::new(0);
    static MAX_BTN_BOTTOM: AtomicI32 = AtomicI32::new(0);

    pub fn update_maximize_button_rect(left: i32, top: i32, right: i32, bottom: i32) {
        MAX_BTN_LEFT.store(left, Ordering::Relaxed);
        MAX_BTN_TOP.store(top, Ordering::Relaxed);
        MAX_BTN_RIGHT.store(right, Ordering::Relaxed);
        MAX_BTN_BOTTOM.store(bottom, Ordering::Relaxed);
    }

    pub fn apply_win11_frameless_polish(window: &impl HasWindowHandle) {
        let Ok(handle) = window.window_handle() else {
            return;
        };
        let RawWindowHandle::Win32(win32) = handle.as_raw() else {
            return;
        };
        let hwnd = HWND(win32.hwnd.get() as *mut core::ffi::c_void);

        unsafe {
            // 1. Dark DWM frame (eliminates white startup/resize border flash)
            let dark: u32 = 1;
            let _ = DwmSetWindowAttribute(
                hwnd,
                DWMWA_USE_IMMERSIVE_DARK_MODE,
                (&dark as *const u32).cast(),
                std::mem::size_of::<u32>() as u32,
            );

            // 2. Native Win11 rounded corners
            let corner: i32 = DWMWCP_ROUND.0;
            let _ = DwmSetWindowAttribute(
                hwnd,
                DWMWA_WINDOW_CORNER_PREFERENCE,
                (&corner as *const i32).cast(),
                std::mem::size_of::<i32>() as u32,
            );

            // 3. 1px DWM glass margin restores native drop shadow on frameless windows
            let margins = MARGINS {
                cxLeftWidth: 1,
                cxRightWidth: 1,
                cyTopHeight: 1,
                cyBottomHeight: 1,
            };
            let _ = DwmExtendFrameIntoClientArea(hwnd, &margins);

            // 4. Ensure WS_MAXIMIZEBOX | WS_MINIMIZEBOX are set so Win11 Snap Layouts activate
            let style = GetWindowLongPtrW(hwnd, GWL_STYLE);
            let desired = style | (WS_MAXIMIZEBOX.0 as isize) | (WS_MINIMIZEBOX.0 as isize);
            if desired != style {
                let _ = SetWindowLongPtrW(hwnd, GWL_STYLE, desired);
            }

            // 5. Subclass WndProc to report HTMAXBUTTON on the custom Maximize button for Win11 Snap Layout flyout
            let _ = SetWindowSubclass(hwnd, Some(snap_layout_subclass), SUBCLASS_ID, 0);
        }
    }

    fn point_in_max_button(hwnd: HWND, lparam: LPARAM) -> bool {
        let sx = (lparam.0 & 0xFFFF) as i16 as i32;
        let sy = ((lparam.0 >> 16) & 0xFFFF) as i16 as i32;
        let mut pt = POINT { x: sx, y: sy };
        unsafe {
            if !ScreenToClient(hwnd, &mut pt).as_bool() {
                return false;
            }
            let mut rc = RECT::default();
            if GetClientRect(hwnd, &mut rc).is_err() {
                return false;
            }
        }
        let l = MAX_BTN_LEFT.load(Ordering::Relaxed);
        let t = MAX_BTN_TOP.load(Ordering::Relaxed);
        let r = MAX_BTN_RIGHT.load(Ordering::Relaxed);
        let b = MAX_BTN_BOTTOM.load(Ordering::Relaxed);
        r > l && b > t && pt.x >= l && pt.x <= r && pt.y >= t && pt.y <= b
    }

    unsafe extern "system" fn snap_layout_subclass(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
        _uid: usize,
        _ref_data: usize,
    ) -> LRESULT {
        match msg {
            WM_NCHITTEST => {
                if point_in_max_button(hwnd, lparam) {
                    return LRESULT(HTMAXBUTTON as isize);
                }
            }
            WM_NCLBUTTONDOWN if wparam.0 == HTMAXBUTTON as usize => {
                // Swallow default classic-button paint while preserving Win11 Snap Layout hover
                return LRESULT(0);
            }
            WM_NCLBUTTONUP if wparam.0 == HTMAXBUTTON as usize => {
                let cmd = if IsZoomed(hwnd).as_bool() {
                    SW_RESTORE
                } else {
                    SW_MAXIMIZE
                };
                let _ = ShowWindow(hwnd, cmd);
                return LRESULT(0);
            }
            _ => {}
        }
        DefSubclassProc(hwnd, msg, wparam, lparam)
    }
}

#[cfg(target_os = "windows")]
pub use imp::{apply_win11_frameless_polish, update_maximize_button_rect};

#[cfg(not(target_os = "windows"))]
pub fn apply_win11_frameless_polish(_window: &impl raw_window_handle::HasWindowHandle) {}

#[cfg(not(target_os = "windows"))]
pub fn update_maximize_button_rect(_left: i32, _top: i32, _right: i32, _bottom: i32) {}

use anyhow::Context;
use tray_icon::menu::{Menu, MenuEvent, MenuId, MenuItem, PredefinedMenuItem};
use tray_icon::{Icon, MouseButton, MouseButtonState, TrayIcon, TrayIconBuilder, TrayIconEvent};

pub const MENU_SHOW_ID: &str = "fognas_tray_show";
pub const MENU_HIDE_ID: &str = "fognas_tray_hide";
pub const MENU_QUIT_ID: &str = "fognas_tray_quit";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayAction {
    ShowWindow,
    HideWindow,
    QuitApp,
}

pub struct AppTray {
    _tray: TrayIcon,
}

impl AppTray {
    pub fn new() -> anyhow::Result<Self> {
        let icon_bytes = include_bytes!("../../desktop-tauri/src-tauri/icons/icon.png");
        let decoded = image::load_from_memory(icon_bytes)
            .context("decode embedded tray icon.png")?
            .into_rgba8();
        let (w, h) = decoded.dimensions();
        let icon = Icon::from_rgba(decoded.into_raw(), w, h).context("create tray icon")?;

        let menu = Menu::new();
        let item_show = MenuItem::with_id(MenuId::new(MENU_SHOW_ID), "显示 FogNAS 主窗口", true, None);
        let item_hide = MenuItem::with_id(MenuId::new(MENU_HIDE_ID), "隐藏到系统托盘", true, None);
        let item_quit = MenuItem::with_id(MenuId::new(MENU_QUIT_ID), "退出 FogNAS", true, None);
        menu.append(&item_show)?;
        menu.append(&item_hide)?;
        menu.append(&PredefinedMenuItem::separator())?;
        menu.append(&item_quit)?;

        let tray = TrayIconBuilder::new()
            .with_tooltip("FogNAS Native (第 0 阶段技术验证)")
            .with_icon(icon)
            .with_menu(Box::new(menu))
            .build()
            .context("build system tray icon")?;

        Ok(Self { _tray: tray })
    }
}

/// Polls pending tray-icon click & menu events (non-blocking, safe to call on UI timer).
pub fn poll_tray_actions() -> Vec<TrayAction> {
    let mut actions = Vec::new();
    while let Ok(ev) = TrayIconEvent::receiver().try_recv() {
        match ev {
            TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            }
            | TrayIconEvent::DoubleClick {
                button: MouseButton::Left,
                ..
            } => {
                actions.push(TrayAction::ShowWindow);
            }
            _ => {}
        }
    }
    while let Ok(ev) = MenuEvent::receiver().try_recv() {
        match ev.id.0.as_str() {
            MENU_SHOW_ID => actions.push(TrayAction::ShowWindow),
            MENU_HIDE_ID => actions.push(TrayAction::HideWindow),
            MENU_QUIT_ID => actions.push(TrayAction::QuitApp),
            _ => {}
        }
    }
    actions
}

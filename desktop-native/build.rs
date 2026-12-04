fn main() {
    for path in [
        "ui/theme.slint",
        "ui/components.slint",
        "ui/home_view.slint",
        "ui/drive_view.slint",
        "ui/nas_view.slint",
        "ui/transfers_view.slint",
        "ui/devices_view.slint",
        "ui/settings_view.slint",
        "ui/preview_modal.slint",
        "ui/app.slint",
        "ui/icons",
    ] {
        println!("cargo:rerun-if-changed={path}");
    }
    let config = slint_build::CompilerConfiguration::new().with_style("fluent-dark".into());
    slint_build::compile_with_config("ui/app.slint", config)
        .expect("Failed to compile Slint UI (ui/app.slint)");
}

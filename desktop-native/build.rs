fn main() {
    for f in [
        "ui/theme.slint",
        "ui/components.slint",
        "ui/nas_view.slint",
        "ui/transfers_view.slint",
        "ui/preview_modal.slint",
        "ui/app.slint",
    ] {
        println!("cargo:rerun-if-changed={f}");
    }

    let config = slint_build::CompilerConfiguration::new().with_style("fluent-dark".into());
    slint_build::compile_with_config("ui/app.slint", config)
        .expect("Failed to compile Slint UI (ui/app.slint)");
}

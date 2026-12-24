fn main() {
    let icon_src = std::path::PathBuf::from("icons/icon.ico");
    let attrs = if icon_src.exists() {
        let out_dir = std::env::var_os("OUT_DIR").map(std::path::PathBuf::from);
        let icon_dst = out_dir.map(|d| d.join("icon.ico"));
        if let Some(dst) = icon_dst {
            let _ = std::fs::copy(&icon_src, &dst);
            tauri_build::Attributes::new()
                .windows_attributes(tauri_build::WindowsAttributes::new().window_icon_path(dst))
        } else {
            tauri_build::Attributes::new()
        }
    } else {
        tauri_build::Attributes::new()
    };
    if let Err(err) = tauri_build::try_build(attrs) {
        panic!("tauri-build failed: {err}");
    }
}

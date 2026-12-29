fn main() {
    // Windows embeds this resource in the executable and uses it for the app window.
    println!("cargo:rerun-if-changed=icons/icon.ico");
    tauri_build::build()
}

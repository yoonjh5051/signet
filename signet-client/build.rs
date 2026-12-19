//! 서버마다 다른 값(주소·이름)을 소스에 적지 않고, 저장소 최상위의 `.signet.env` 에서 읽어 빌드에 넣는다.
//! 파일이나 키가 없으면 빈 문자열이다. 그때 앱은 기본 서버 없이 뜨고, 첫 실행 안내에서 주소를 묻는다.

use std::path::Path;

const KEYS: [&str; 3] = ["SIGNET_SERVER_URL", "SIGNET_ACCOUNT_URL", "SIGNET_SERVER_NAME"];

fn main() {
    let dir = std::env::var("CARGO_MANIFEST_DIR").unwrap_or_default();
    let file = Path::new(&dir).join("..").join(".signet.env");
    println!("cargo:rerun-if-changed={}", file.display());
    println!("cargo:rerun-if-changed=build.rs");
    let text = std::fs::read_to_string(&file).unwrap_or_default();
    for key in KEYS {
        println!("cargo:rustc-env={key}={}", value(&text, key));
    }
}

/// `KEY=값` 줄에서 값을 꺼낸다. `#` 줄과 빈 줄은 건너뛰고, 값을 감싼 따옴표는 벗긴다.
/// 화면과 주소에 쓰는 값이라 제어 문자가 섞인 값은 버린다.
fn value(text: &str, key: &str) -> String {
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let Some((k, v)) = line.split_once('=') else { continue };
        if k.trim() != key {
            continue;
        }
        let v = v.trim();
        let v = v.strip_prefix('"').and_then(|s| s.strip_suffix('"')).or_else(|| v.strip_prefix('\'').and_then(|s| s.strip_suffix('\''))).unwrap_or(v);
        if v.len() > 200 || v.chars().any(|c| c.is_control()) {
            return String::new();
        }
        return v.to_string();
    }
    String::new()
}

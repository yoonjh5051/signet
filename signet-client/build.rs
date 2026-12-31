//! 서버마다 다른 값(주소)을 소스에 적지 않고, 저장소 최상위의 `.signet.env` 에서 읽어 빌드에 넣는다.
//! 파일이나 키가 없으면 빈 문자열이다. 그때 앱은 기본 서버 없이 뜨고, 첫 실행 안내에서 주소를 묻는다.
//! 형식이 틀린 값은 경고만 하고 그대로 넘기며, 앱이 빈 값처럼 다룬다(`settings::default_server`).
//!
//! 실행 파일 아이콘(`assets/signet.ico`)도 여기서 넣는다. rc.exe 없이 리소스 파일(.res)을 직접 만들어
//! 링커(link.exe 는 .res 를 바로 받는다)에 넘긴다.

use std::path::Path;

const KEYS: [&str; 1] = ["SIGNET_SERVER_URL"];

fn main() {
    let dir = std::env::var("CARGO_MANIFEST_DIR").unwrap_or_default();
    let file = Path::new(&dir).join("..").join(".signet.env");
    println!("cargo:rerun-if-changed={}", file.display());
    println!("cargo:rerun-if-changed=build.rs");
    let text = std::fs::read_to_string(&file).unwrap_or_default();
    for key in KEYS {
        let v = value(&text, key).trim_end_matches('/').to_string();
        // 앱은 올바른 주소일 때만 그 주소를 쓴다(`settings::default_server`). 틀렸으면 빌드할 때 알려 준다.
        if key == "SIGNET_SERVER_URL" && !v.is_empty() && !valid_server_url(&v) {
            println!("cargo:warning=.signet.env 의 SIGNET_SERVER_URL 이 https://…/ops/v1 형식이 아닙니다. 앱이 이 주소로 고정되지 않고 첫 실행 때 주소를 묻습니다");
        }
        println!("cargo:rustc-env={key}={v}");
    }
    embed_icon(Path::new(&dir));
}

/// `assets/signet.ico` 를 RT_ICON·RT_GROUP_ICON 리소스로 묶어 두 실행 파일에 넣는다 (탐색기·바로 가기의 아이콘).
fn embed_icon(dir: &Path) {
    let ico = dir.join("assets").join("signet.ico");
    println!("cargo:rerun-if-changed={}", ico.display());
    if std::env::var("CARGO_CFG_TARGET_ENV").as_deref() != Ok("msvc") {
        return;
    }
    let Ok(data) = std::fs::read(&ico) else { return };
    let Some(res) = icon_res(&data) else {
        println!("cargo:warning=assets/signet.ico 를 읽지 못해 실행 파일 아이콘을 넣지 않습니다");
        return;
    };
    let out = Path::new(&std::env::var("OUT_DIR").unwrap_or_default()).join("signet-icon.res");
    if std::fs::write(&out, res).is_ok() {
        println!("cargo:rustc-link-arg-bins={}", out.display());
    }
}

/// .ico 파일 → .res 내용. 프레임마다 RT_ICON(3, 이름 1..), 묶음 하나를 RT_GROUP_ICON(14, 이름 1).
fn icon_res(ico: &[u8]) -> Option<Vec<u8>> {
    let u16_at = |o: usize| Some(u16::from_le_bytes(ico.get(o..o + 2)?.try_into().ok()?));
    let u32_at = |o: usize| Some(u32::from_le_bytes(ico.get(o..o + 4)?.try_into().ok()?));
    if u16_at(0)? != 0 || u16_at(2)? != 1 {
        return None;
    }
    let count = u16_at(4)? as usize;
    let mut res = Vec::new();
    entry(&mut res, 0, 0, 0, &[]); // .res 파일은 빈 항목으로 시작한다.
    let mut group = Vec::new();
    group.extend_from_slice(&[0, 0, 1, 0]);
    group.extend_from_slice(&(count as u16).to_le_bytes());
    for i in 0..count {
        let d = 6 + i * 16;
        let (size, off) = (u32_at(d + 8)? as usize, u32_at(d + 12)? as usize);
        let image = ico.get(off..off + size)?;
        let id = (i + 1) as u16;
        entry(&mut res, 3, id, 0x1010, image);
        group.extend_from_slice(ico.get(d..d + 12)?); // 너비, 높이, 색 수, 예약, 면, 비트, 크기
        group.extend_from_slice(&id.to_le_bytes());
    }
    entry(&mut res, 14, 1, 0x1030, &group);
    Some(res)
}

/// 리소스 항목 하나: 머리(번호로 된 종류·이름, 언어 중립) + 4바이트로 맞춘 내용.
fn entry(out: &mut Vec<u8>, kind: u16, name: u16, flags: u16, data: &[u8]) {
    out.extend_from_slice(&(data.len() as u32).to_le_bytes());
    out.extend_from_slice(&32u32.to_le_bytes());
    out.extend_from_slice(&[0xFF, 0xFF]);
    out.extend_from_slice(&kind.to_le_bytes());
    out.extend_from_slice(&[0xFF, 0xFF]);
    out.extend_from_slice(&name.to_le_bytes());
    out.extend_from_slice(&0u32.to_le_bytes()); // DataVersion
    out.extend_from_slice(&flags.to_le_bytes());
    out.extend_from_slice(&0u16.to_le_bytes()); // LanguageId
    out.extend_from_slice(&0u32.to_le_bytes()); // Version
    out.extend_from_slice(&0u32.to_le_bytes()); // Characteristics
    out.extend_from_slice(data);
    while !out.len().is_multiple_of(4) {
        out.push(0);
    }
}

/// `settings::valid_server_url` 과 같은 규칙: `https://호스트[:포트]/…/ops/v1`. 한쪽을 고치면 다른 쪽도 고친다.
fn valid_server_url(url: &str) -> bool {
    let Some(rest) = url.strip_prefix("https://") else { return false };
    let Some((authority, path)) = rest.split_once('/') else { return false };
    let (host, port) = authority.rsplit_once(':').map_or((authority, None), |(h, p)| (h, Some(p)));
    let host_ok = !host.is_empty() && host.len() <= 253 && host.contains('.') && !host.starts_with(['.', '-']) && host.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-'));
    host_ok
        && port.is_none_or(|p| p.parse::<u16>().is_ok())
        && path.ends_with("ops/v1")
        && url.len() <= 200
        && path.bytes().all(|c| c.is_ascii_alphanumeric() || matches!(c, b'/' | b'.' | b'_' | b'-' | b'~'))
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

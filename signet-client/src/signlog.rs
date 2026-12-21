//! 서명 요청의 내용 읽기와 서명 기록(`sign-log.jsonl`).
//!
//! 기록에는 서명된 객체의 해시를 남긴다. 서버가 본 커밋이 이 기록에 없으면 "낯선 커밋"이다.

use std::io::Write;

use serde::{Deserialize, Serialize};

use crate::paths;

/// git 이 넘긴 인자에서 서명 요청을 읽는다: `-Y sign -n git -f <키> [-U] <파일>`.
#[derive(Debug, PartialEq)]
pub struct SignArgs {
    pub key: String,
    pub file: String,
    /// `-n` 의 값. git 은 늘 `git` 이다.
    pub namespace: Option<String>,
}

pub fn is_sign(args: &[String]) -> bool {
    args.len() >= 2 && args[0] == "-Y" && args[1] == "sign"
}

pub fn parse_sign_args(args: &[String]) -> Option<SignArgs> {
    if !is_sign(args) {
        return None;
    }
    let key = args.iter().position(|a| a == "-f").and_then(|i| args.get(i + 1))?.clone();
    let file = args.last()?.clone();
    if file.starts_with('-') || file == key {
        return None;
    }
    let namespace = args.iter().position(|a| a == "-n").and_then(|i| args.get(i + 1)).cloned();
    Some(SignArgs { key, file, namespace })
}

#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Default)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    Commit,
    Tag,
    /// push 인증서 등 그 밖의 내용.
    #[default]
    #[serde(other)]
    Other,
}

impl Kind {
    pub fn label(self) -> &'static str {
        match self {
            Kind::Commit => "커밋",
            Kind::Tag => "태그",
            Kind::Other => "기타",
        }
    }
}

/// 서명할 내용이 무엇인지 (암호 창에 보여 준다).
#[derive(Debug, Clone, Default)]
pub struct Payload {
    pub kind: Kind,
    /// 커밋 제목 또는 태그 이름.
    pub subject: String,
    pub author: Option<String>,
}

pub fn describe(buf: &[u8]) -> Payload {
    let text = String::from_utf8_lossy(buf);
    let (header, body) = text.split_once("\n\n").unwrap_or((&text, ""));
    let first_body_line = body.lines().next().unwrap_or("").trim().to_string();
    let field = |name: &str| header.lines().find_map(|l| l.strip_prefix(name)).map(|v| v.trim().to_string());
    if header.starts_with("tree ") {
        let author = field("author ").map(|a| a.split(" <").next().unwrap_or("").to_string());
        Payload { kind: Kind::Commit, subject: first_body_line, author }
    } else if header.starts_with("object ") && header.contains("\ntag ") {
        let name = field("tag ").unwrap_or_default();
        let subject = if first_body_line.is_empty() { name } else { format!("{name} — {first_body_line}") };
        Payload { kind: Kind::Tag, subject, author: None }
    } else {
        Payload { kind: Kind::Other, subject: text.lines().next().unwrap_or("").trim().to_string(), author: None }
    }
}

/// 서명을 붙인 뒤의 객체 내용을 git 과 같은 방식으로 만든다 — 해시를 구하기 위해서다.
/// 커밋은 헤더 끝에 `gpgsig` 를 넣고, 태그는 내용 끝에 서명을 붙인다.
pub fn signed_object(buf: &[u8], sig: &[u8], kind: Kind, object_format: &str) -> Option<Vec<u8>> {
    // git 은 서명을 읽은 뒤 CR 을 지운다.
    let mut clean = Vec::with_capacity(sig.len());
    for (i, &b) in sig.iter().enumerate() {
        if b == b'\r' && sig.get(i + 1) == Some(&b'\n') {
            continue;
        }
        clean.push(b);
    }
    match kind {
        Kind::Tag => {
            let mut out = buf.to_vec();
            out.extend_from_slice(&clean);
            Some(out)
        }
        Kind::Commit => {
            let pos = buf.windows(2).position(|w| w == b"\n\n").map(|p| p + 1).unwrap_or(buf.len());
            let header: &[u8] = if object_format == "sha256" { b"gpgsig-sha256" } else { b"gpgsig" };
            let mut out = buf[..pos].to_vec();
            out.extend_from_slice(header);
            for line in clean.split_inclusive(|&b| b == b'\n') {
                out.push(b' ');
                out.extend_from_slice(line);
            }
            out.extend_from_slice(&buf[pos..]);
            Some(out)
        }
        Kind::Other => None,
    }
}

#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Default)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Signed,
    /// 사용자가 거부했거나 잠금을 풀지 않음.
    Denied,
    #[default]
    #[serde(other)]
    Failed,
}

impl Outcome {
    pub fn label(self) -> &'static str {
        match self {
            Outcome::Signed => "서명 완료",
            Outcome::Denied => "거부",
            Outcome::Failed => "실패",
        }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct SignRecord {
    /// UTC 시각.
    pub at: String,
    pub repo: String,
    pub branch: Option<String>,
    pub kind: Kind,
    pub subject: String,
    /// 서명된 커밋·태그의 해시. 구하지 못했으면 없다.
    pub object: Option<String>,
    pub fingerprint: Option<String>,
    pub outcome: Outcome,
}

pub fn append(rec: &SignRecord) {
    if let Ok(mut line) = serde_json::to_vec(rec) {
        line.push(b'\n');
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(paths::sign_log_file()) {
            let _ = f.write_all(&line);
        }
    }
}

pub fn load_all() -> Vec<SignRecord> {
    let Ok(text) = std::fs::read_to_string(paths::sign_log_file()) else {
        return Vec::new();
    };
    text.lines().filter_map(|l| serde_json::from_str(l).ok()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn v(a: &[&str]) -> Vec<String> {
        a.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn sign_args() {
        let a = v(&["-Y", "sign", "-n", "git", "-f", "C:/k/git_signing.pub", r"C:\Temp/.git_signing_buffer_tmpX"]);
        assert_eq!(
            parse_sign_args(&a),
            Some(SignArgs { key: "C:/k/git_signing.pub".into(), file: r"C:\Temp/.git_signing_buffer_tmpX".into(), namespace: Some("git".into()) })
        );
        let u = v(&["-Y", "sign", "-n", "git", "-f", "k.pub", "-U", "buf"]);
        assert_eq!(parse_sign_args(&u).unwrap().file, "buf");
        let approve = v(&["-Y", "sign", "-n", "signet-approve", "-f", "k.pub", "buf"]);
        assert_eq!(parse_sign_args(&approve).unwrap().namespace.as_deref(), Some("signet-approve"));
        assert!(parse_sign_args(&v(&["-Y", "verify", "-n", "git", "-f", "allowed", "-s", "sig"])).is_none());
        assert!(parse_sign_args(&v(&["-Y", "sign", "-n", "git", "-f", "k.pub"])).is_none());
    }

    #[test]
    fn payloads() {
        let c = describe("tree 0858\nauthor 윤 <a@b> 1797663530 +0900\ncommitter 윤 <a@b> 1797663530 +0900\n\n첫 커밋 — 서명 시험\n\n본문\n".as_bytes());
        assert_eq!(c.kind, Kind::Commit);
        assert_eq!(c.subject, "첫 커밋 — 서명 시험");
        assert_eq!(c.author.as_deref(), Some("윤"));
        let t = describe(b"object 1e79\ntype commit\ntag v0\ntagger x <a@b> 1 +0900\n\ntag test\n");
        assert_eq!(t.kind, Kind::Tag);
        assert_eq!(t.subject, "v0 — tag test");
        assert_eq!(describe(b"certificate version 0.1\npusher x\n").kind, Kind::Other);
    }

    #[test]
    fn gpgsig_header_is_inserted_like_git() {
        let buf = b"tree t\nauthor a\ncommitter c\n\nmsg\n";
        let sig = b"-----BEGIN SSH SIGNATURE-----\r\nAAAA\r\n-----END SSH SIGNATURE-----\r\n";
        let out = signed_object(buf, sig, Kind::Commit, "sha1").unwrap();
        assert_eq!(
            String::from_utf8(out).unwrap(),
            "tree t\nauthor a\ncommitter c\ngpgsig -----BEGIN SSH SIGNATURE-----\n AAAA\n -----END SSH SIGNATURE-----\n\nmsg\n"
        );
        let tag = signed_object(b"object o\n\nm\n", b"SIG\n", Kind::Tag, "sha1").unwrap();
        assert_eq!(tag, b"object o\n\nm\nSIG\n");
    }
}

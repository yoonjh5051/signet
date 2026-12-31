//! 서명 요청의 내용 읽기와 서명 기록(`sign-log.jsonl`).
//!
//! 기록에는 서명된 객체의 해시를 남긴다. 서버가 본 커밋이 이 기록에 없으면 "낯선 커밋"이다.

use std::io::Write;

use serde::{Deserialize, Serialize};

use crate::paths;

/// git 이 넘긴 인자에서 읽어 낸 서명 요청.
///
/// 받는 모양은 git 이 보내는 `-Y sign -n <용도> -f <키> [-U] <파일>` 하나뿐이다. 순서가 다르거나,
/// 같은 옵션이 두 번 오거나, 다른 옵션이 섞인 요청은 서명 요청으로 보지 않는다. `ssh-keygen` 은 같은
/// 옵션이 여러 번 오면 마지막 값을 쓰므로, 느슨하게 읽으면 앱이 본 값과 실제로 쓰이는 값이 달라질 수 있다
/// (`-n git … -n signet-approve` 로 승인 서명을 꾸미는 길).
#[derive(Debug, Clone, PartialEq)]
pub struct SignArgs {
    pub key: String,
    pub file: String,
    /// `-n` 의 값. git 은 항상 `git` 이다.
    pub namespace: String,
    /// `-U`: `-f` 의 파일이 공개 키이고 개인 키는 ssh-agent 에 있다.
    pub agent: bool,
}

impl SignArgs {
    /// `file` 을 서명하는 `ssh-keygen` 인자. 받은 인자를 그대로 넘기지 않고, 읽어 낸 값으로 새로 만든다.
    pub fn argv(&self, file: &str) -> Vec<String> {
        let mut out: Vec<String> = ["-Y", "sign", "-n", &self.namespace, "-f", &self.key].map(str::to_string).into();
        if self.agent {
            out.push("-U".into());
        }
        out.push(file.to_string());
        out
    }
}

pub fn is_sign(args: &[String]) -> bool {
    args.len() >= 2 && args[0] == "-Y" && args[1] == "sign"
}

pub fn parse_sign_args(args: &[String]) -> Option<SignArgs> {
    let a: Vec<&str> = args.iter().map(String::as_str).collect();
    let (namespace, key, agent, file) = match a.as_slice() {
        ["-Y", "sign", "-n", ns, "-f", key, file] => (*ns, *key, false, *file),
        ["-Y", "sign", "-n", ns, "-f", key, "-U", file] => (*ns, *key, true, *file),
        _ => return None,
    };
    // 값 자리에 옵션이 온 것(`-f -U buf` 등)은 받지 않는다.
    if [namespace, key, file].iter().any(|v| v.is_empty() || v.starts_with('-')) || file == key {
        return None;
    }
    Some(SignArgs { key: key.into(), file: file.into(), namespace: namespace.into(), agent })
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

/// 서명 기록에 남길 줄 수. 낯선 커밋을 알아보는 데는 최근 것만 있으면 된다(서버의 마지막 커밋은 최근 것이다).
/// 저장소 경로, 브랜치, 커밋 제목이 남는 기록이라 끝없이 쌓지 않는다.
const KEEP_RECORDS: usize = 5000;

/// 서명 기록을 읽는다. `KEEP_RECORDS` 보다 많으면 오래된 것을 지운 파일로 바꿔 둔다.
pub fn load_all() -> Vec<SignRecord> {
    let path = paths::sign_log_file();
    let Ok(text) = std::fs::read_to_string(&path) else {
        return Vec::new();
    };
    let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
    if lines.len() > KEEP_RECORDS {
        let keep = &lines[lines.len() - KEEP_RECORDS..];
        let tmp = path.with_extension("jsonl.tmp");
        let mut body = keep.join("\n");
        body.push('\n');
        if std::fs::write(&tmp, body).is_ok() {
            let _ = std::fs::rename(&tmp, &path);
        }
        return keep.iter().filter_map(|l| serde_json::from_str(l).ok()).collect();
    }
    lines.iter().filter_map(|l| serde_json::from_str(l).ok()).collect()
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
        let sa = parse_sign_args(&a).unwrap();
        assert_eq!(
            sa,
            SignArgs { key: "C:/k/git_signing.pub".into(), file: r"C:\Temp/.git_signing_buffer_tmpX".into(), namespace: "git".into(), agent: false }
        );
        assert_eq!(sa.argv(&sa.file), a);
        let u = v(&["-Y", "sign", "-n", "git", "-f", "k.pub", "-U", "buf"]);
        let su = parse_sign_args(&u).unwrap();
        assert!(su.agent);
        assert_eq!(su.file, "buf");
        assert_eq!(su.argv("copy"), v(&["-Y", "sign", "-n", "git", "-f", "k.pub", "-U", "copy"]));
        let approve = v(&["-Y", "sign", "-n", "signet-approve", "-f", "k.pub", "buf"]);
        assert_eq!(parse_sign_args(&approve).unwrap().namespace, "signet-approve");
        assert!(parse_sign_args(&v(&["-Y", "verify", "-n", "git", "-f", "allowed", "-s", "sig"])).is_none());
        assert!(parse_sign_args(&v(&["-Y", "sign", "-n", "git", "-f", "k.pub"])).is_none());
    }

    /// git 이 보내는 모양이 아니면 서명 요청으로 보지 않는다. `ssh-keygen` 은 겹친 옵션의 마지막 값을 쓴다.
    #[test]
    fn sign_args_reject_other_shapes() {
        for bad in [
            // 용도를 두 번: 앱은 git 으로 보고 ssh-keygen 은 signet-approve 로 서명하게 하려는 것
            &["-Y", "sign", "-n", "git", "-f", "k.pub", "-n", "signet-approve", "buf"][..],
            &["-Y", "sign", "-n", "git", "-n", "signet-approve", "-f", "k.pub", "buf"],
            // 키를 두 번
            &["-Y", "sign", "-n", "git", "-f", "k.pub", "-f", "other", "buf"],
            // 붙여 쓴 옵션, 다른 옵션, 순서가 다른 것
            &["-Y", "sign", "-n", "git", "-f", "k.pub", "-nsignet-approve", "buf"],
            &["-Y", "sign", "-n", "git", "-f", "k.pub", "-O", "hashalg=sha256", "buf"],
            &["-Y", "sign", "-f", "k.pub", "-n", "git", "buf"],
            &["-Y", "sign", "-n", "git", "-f", "k.pub", "-U", "-U", "buf"],
            // 값 자리에 옵션
            &["-Y", "sign", "-n", "git", "-f", "-U", "buf"],
            &["-Y", "sign", "-n", "-f", "-f", "k.pub", "buf"],
            &["-Y", "sign", "-n", "git", "-f", "k.pub", "-U"],
            &["-Y", "sign", "-n", "git", "-f", "k.pub", "k.pub"],
            &["-Y", "sign", "-n", "", "-f", "k.pub", "buf"],
        ] {
            assert!(parse_sign_args(&v(bad)).is_none(), "{bad:?}");
        }
    }

    #[test]
    fn payloads() {
        let c = describe("tree 0858\nauthor 윤 <a@b> 1797663530 +0900\ncommitter 윤 <a@b> 1797663530 +0900\n\n첫 커밋 — 서명 테스트\n\n본문\n".as_bytes());
        assert_eq!(c.kind, Kind::Commit);
        assert_eq!(c.subject, "첫 커밋 — 서명 테스트");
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

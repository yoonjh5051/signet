//! 명령줄 git 호출: 설정 읽기·쓰기, 저장소 정보, 객체 해시.

use std::path::Path;
use std::process::Command;

use crate::util::{run_hidden, run_hidden_with_input};

fn git(cwd: Option<&Path>) -> Command {
    let mut c = Command::new(crate::deps::git_exe());
    if let Some(d) = cwd {
        c.current_dir(d);
    }
    // 서명 요청에서 물려받았을 수 있는 값이 다른 저장소를 가리키지 않게 한다.
    c.env_remove("GIT_DIR").env_remove("GIT_WORK_TREE").env_remove("GIT_INDEX_FILE");
    c
}

/// 설정은 사용자 전체(`--global`)에만 읽고 쓴다.
fn config_cmd() -> Command {
    let mut c = git(None);
    c.args(["config", "--global"]);
    c
}

fn stderr_of(out: &std::process::Output) -> String {
    String::from_utf8_lossy(&out.stderr).trim().to_string()
}

pub fn config_get(key: &str) -> Option<String> {
    let out = run_hidden(config_cmd().args(["--get", key])).ok()?;
    if !out.status.success() {
        return None;
    }
    Some(String::from_utf8_lossy(&out.stdout).trim_end_matches(['\r', '\n']).to_string())
}

pub fn config_set(key: &str, value: &str) -> Result<(), String> {
    // 같은 키가 여러 줄이면 git 은 마지막 값을 쓴다. 한 줄로 바꾼다.
    let out = run_hidden(config_cmd().args(["--replace-all", key, value])).map_err(|e| format!("git을 실행하지 못했습니다: {e}"))?;
    if out.status.success() {
        Ok(())
    } else {
        Err(stderr_of(&out))
    }
}

pub fn config_unset(key: &str) -> Result<(), String> {
    // `--unset` 은 같은 키가 여러 줄일 때도 5 로 끝나고 지우지 않는다. `--unset-all` 의 5 는 없던 값뿐이다.
    let out = run_hidden(config_cmd().args(["--unset-all", key])).map_err(|e| format!("git을 실행하지 못했습니다: {e}"))?;
    // 5 = 원래 없던 값. 실패로 보지 않는다.
    if out.status.success() || out.status.code() == Some(5) {
        Ok(())
    } else {
        Err(stderr_of(&out))
    }
}

pub fn available() -> bool {
    run_hidden(git(None).arg("--version")).map(|o| o.status.success()).unwrap_or(false)
}

/// 서명 요청이 온 저장소의 정보.
#[derive(Clone, Debug, Default)]
pub struct RepoInfo {
    /// 작업 폴더의 최상위. git 저장소가 아니면 요청이 온 폴더.
    pub toplevel: String,
    /// 지금 브랜치. 리베이스 중이면 리베이스하고 있는 브랜치.
    pub branch: Option<String>,
    /// `gpgsig` 헤더 이름을 정하는 해시 형식 (`sha1` / `sha256`).
    pub format: String,
}

pub fn repo_info(cwd: &Path) -> RepoInfo {
    let mut info = RepoInfo { toplevel: cwd.to_string_lossy().to_string(), branch: None, format: "sha1".into() };
    let Ok(out) = run_hidden(git(Some(cwd)).args(["rev-parse", "--show-toplevel", "--absolute-git-dir", "--show-object-format"])) else {
        return info;
    };
    if !out.status.success() {
        return info;
    }
    let text = String::from_utf8_lossy(&out.stdout).to_string();
    let mut lines = text.lines();
    if let Some(top) = lines.next() {
        info.toplevel = if cfg!(windows) { top.replace('/', "\\") } else { top.to_string() };
    }
    let git_dir = lines.next().unwrap_or("").to_string();
    if let Some(f) = lines.next() {
        info.format = f.trim().to_string();
    }
    if let Ok(o) = run_hidden(git(Some(cwd)).args(["symbolic-ref", "--short", "-q", "HEAD"])) {
        let b = String::from_utf8_lossy(&o.stdout).trim().to_string();
        if o.status.success() && !b.is_empty() {
            info.branch = Some(b);
        }
    }
    if info.branch.is_none() && !git_dir.is_empty() {
        // 리베이스 중에는 HEAD 가 떨어져 있다. 어느 브랜치를 고치는 중인지 읽는다.
        for sub in ["rebase-merge", "rebase-apply"] {
            if let Ok(s) = std::fs::read_to_string(Path::new(&git_dir).join(sub).join("head-name")) {
                let s = s.trim();
                if let Some(b) = s.strip_prefix("refs/heads/") {
                    info.branch = Some(b.to_string());
                    break;
                }
            }
        }
    }
    info
}

/// 객체 내용으로 git 이 붙일 해시를 구한다 (저장소에 쓰지는 않는다).
pub fn hash_object(cwd: &Path, kind: &str, content: &[u8]) -> Option<String> {
    let out = run_hidden_with_input(git(Some(cwd)).args(["hash-object", "-t", kind, "--stdin"]), content).ok()?;
    if !out.status.success() {
        return None;
    }
    let h = String::from_utf8_lossy(&out.stdout).trim().to_string();
    (h.len() >= 40 && h.bytes().all(|b| b.is_ascii_hexdigit())).then_some(h)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 같은 키가 두 줄 있는 설정도 끄고 바꾼다. 이 PC 의 git 설정 대신 임시 파일을 쓴다.
    #[test]
    fn config_with_repeated_key() {
        let file = std::env::temp_dir().join(format!("signet-gitconfig-{}", std::process::id()));
        std::env::set_var("GIT_CONFIG_GLOBAL", &file);
        let twice = "[commit]\n\tgpgsign = true\n[commit]\n\tgpgsign = true\n";
        std::fs::write(&file, twice).unwrap();
        assert_eq!(config_unset("commit.gpgsign"), Ok(()));
        assert_eq!(config_get("commit.gpgsign"), None);
        assert_eq!(config_unset("commit.gpgsign"), Ok(()), "없던 값은 실패가 아니다");
        std::fs::write(&file, twice).unwrap();
        assert_eq!(config_set("commit.gpgsign", "false"), Ok(()));
        assert_eq!(config_get("commit.gpgsign").as_deref(), Some("false"));
        std::env::remove_var("GIT_CONFIG_GLOBAL");
        let _ = std::fs::remove_file(&file);
    }
}

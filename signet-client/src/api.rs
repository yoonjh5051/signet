//! 서버 창구가 주는 응답의 형식 (docs/ops-api-spec.md).
//!
//! 지킬 것: 모르는 필드는 무시하고, 모르는 enum 값은 `Unknown` 으로 받고,
//! `null` 이 올 수 있는 값은 `Option` 으로 받는다. `id`·`cursor` 는 문자열이다.

use std::collections::BTreeMap;

use serde::{Deserialize, Deserializer, Serialize};
use serde_json::Value;

/// `null` 이 와도 기본값으로 받는다.
fn nd<'de, D, T>(d: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: Default + Deserialize<'de>,
{
    Ok(Option::<T>::deserialize(d)?.unwrap_or_default())
}

macro_rules! open_enum {
    ($name:ident { $($variant:ident),+ $(,)? }) => {
        #[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq, Debug, Default)]
        #[serde(rename_all = "snake_case")]
        pub enum $name {
            $($variant,)+
            /// 이 앱이 모르는 값 (서버가 나중에 늘린 값).
            #[default]
            #[serde(other)]
            Unknown,
        }
    };
}

open_enum!(Mode { Observe, Enforce });
open_enum!(SigStatus { Valid, Untrusted, None });
open_enum!(SigKind { Ssh, Pgp });
open_enum!(CiState { Passed, Failed, Pending, None });
open_enum!(StackState { Idle, Pending, Deploying, Failed, Rejected, Skipped, WaitingRepo });
open_enum!(UpsStatus { Online, OnBattery });
open_enum!(BackupResult { Ok, Stale });
open_enum!(Severity { Info, Warning, Critical });
open_enum!(DeployResult { Observed, Succeeded, Failed, Rejected, Skipped });

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Status {
    pub generated_at: Option<String>,
    pub server_version: Option<ServerVersion>,
    #[serde(deserialize_with = "nd")]
    pub mode: Mode,
    /// 앱에서 스택을 추가·제외할 수 있는지와 그 범위 (v0.5).
    #[serde(deserialize_with = "nd")]
    pub remote_stacks: RemoteStacks,
    #[serde(deserialize_with = "nd")]
    pub stacks: Vec<Stack>,
    pub containers: Option<Containers>,
    pub host: Option<Host>,
    #[serde(deserialize_with = "nd")]
    pub backups: BTreeMap<String, Backup>,
}

/// 원격 스택 추가 설정. 범위는 서버가 정하고 앱은 보여 주기만 한다.
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct RemoteStacks {
    #[serde(deserialize_with = "nd")]
    pub enabled: bool,
    /// 추가할 수 있는 저장소의 소유자.
    pub owner: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub templates: Vec<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct ServerVersion {
    pub commit: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub dirty: bool,
    pub installed_at: Option<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Stack {
    #[serde(deserialize_with = "nd")]
    pub name: String,
    pub repo: Option<String>,
    pub branch: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub mode: Mode,
    pub deployed_commit: Option<String>,
    pub deployed_at: Option<String>,
    pub github_tip: Option<String>,
    pub github_tip_subject: Option<String>,
    pub github_tip_seen_at: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub signature: Signature,
    #[serde(deserialize_with = "nd")]
    pub ci: Ci,
    #[serde(deserialize_with = "nd")]
    pub in_sync: bool,
    #[serde(deserialize_with = "nd")]
    pub state: StackState,
    /// signet 이 이 스택에 내린 마지막 판정 (v0.4). 판정한 적이 없으면 없다.
    pub last_deploy: Option<LastDeploy>,
    /// 지금 배포 중 (v0.4).
    #[serde(deserialize_with = "nd")]
    pub deploying: bool,
    /// CI 를 기다리는 중이면 그 상태 (`pending` / `none` / `unknown`) (v0.4).
    pub waiting_ci: Option<String>,
    /// 앱에서 추가한 스택 (v0.5).
    #[serde(deserialize_with = "nd")]
    pub managed: bool,
    /// 서버가 아직 저장소를 읽지 못한 스택의 배포 키(공개 키). GitHub 에 등록해야 한다 (v0.5).
    pub deploy_key: Option<String>,
    /// 저장소의 `signet.config.toml` 로 연 주소 (첫 호스트).
    pub url: Option<String>,
    /// 이 스택이 연 호스트 이름들.
    #[serde(deserialize_with = "nd")]
    pub hosts: Vec<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct LastDeploy {
    #[serde(deserialize_with = "nd")]
    pub id: String,
    pub commit: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub result: DeployResult,
    pub failed_step: Option<String>,
    pub reason: Option<String>,
    pub finished_at: Option<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Signature {
    #[serde(deserialize_with = "nd")]
    pub status: SigStatus,
    pub principal: Option<String>,
    pub fingerprint: Option<String>,
    pub kind: Option<SigKind>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Ci {
    #[serde(deserialize_with = "nd")]
    pub state: CiState,
    pub total: Option<i64>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Containers {
    pub running: Option<i64>,
    pub total: Option<i64>,
    #[serde(deserialize_with = "nd")]
    pub unhealthy: Vec<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Host {
    #[serde(deserialize_with = "nd")]
    pub disk: Vec<Disk>,
    #[serde(deserialize_with = "nd")]
    pub reboot_required: bool,
    pub updates: Option<Updates>,
    pub cert_expires_at: Option<String>,
    pub ups: Option<Ups>,
    #[serde(deserialize_with = "nd")]
    pub ssh_banned: Vec<Value>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Disk {
    #[serde(deserialize_with = "nd")]
    pub mount: String,
    pub used_pct: Option<f64>,
    pub free_gb: Option<f64>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Updates {
    pub pending: Option<i64>,
    pub security: Option<i64>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Ups {
    #[serde(deserialize_with = "nd")]
    pub status: UpsStatus,
    #[serde(deserialize_with = "nd")]
    pub low_battery: bool,
    pub charge_pct: Option<f64>,
    pub runtime_s: Option<i64>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Backup {
    pub last_ok_at: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub last_result: BackupResult,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct DeployList {
    #[serde(deserialize_with = "nd")]
    pub deploys: Vec<Deploy>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Deploy {
    #[serde(deserialize_with = "nd")]
    pub id: String,
    pub stack: Option<String>,
    pub branch: Option<String>,
    pub commit: Option<String>,
    pub subject: Option<String>,
    pub signer_fingerprint: Option<String>,
    pub started_at: Option<String>,
    pub finished_at: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub result: DeployResult,
    pub failed_step: Option<String>,
    /// 서명한 키의 등록 이름 (v0.4).
    pub signer: Option<String>,
    /// 실패·거부·건너뜀의 사유. 서버가 준 문자열을 그대로 보여 준다 (v0.4).
    pub reason: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub steps: Vec<DeployStep>,
    /// 서버에서 root 가 손으로 돌린 배포 (v0.4).
    #[serde(deserialize_with = "nd")]
    pub manual: bool,
    /// 배포 로그의 끝 60KB. `GET /deploys/{id}` 에만 붙고, 목록에는 없다 (v0.4).
    pub log: Option<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct DeployStep {
    #[serde(deserialize_with = "nd")]
    pub name: String,
    pub seconds: Option<f64>,
    pub ok: Option<bool>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct SignerList {
    #[serde(deserialize_with = "nd")]
    pub signers: Vec<Signer>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Signer {
    #[serde(deserialize_with = "nd")]
    pub principal: String,
    pub key_type: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub fingerprint: String,
    pub comment: Option<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct EventBatch {
    #[serde(deserialize_with = "nd")]
    pub events: Vec<Event>,
    pub cursor: Option<String>,
}

/// 사건 하나. 종류마다 덧붙는 필드는 `extra` 에 그대로 담는다.
#[derive(Serialize, Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Event {
    #[serde(deserialize_with = "nd")]
    pub id: String,
    #[serde(deserialize_with = "nd")]
    pub at: String,
    #[serde(deserialize_with = "nd")]
    pub severity: Severity,
    #[serde(rename = "type", deserialize_with = "nd")]
    pub kind: String,
    #[serde(deserialize_with = "nd")]
    pub title: String,
    #[serde(deserialize_with = "nd")]
    pub detail: String,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

impl Event {
    /// 덧붙은 필드 중 문자열인 것.
    pub fn extra_str(&self, key: &str) -> Option<&str> {
        self.extra.get(key).and_then(|v| v.as_str())
    }
}

/// `POST /signers` 요청. 비밀번호가 들어 있으므로 보낸 뒤 바로 지운다.
#[derive(Serialize)]
pub struct EnrollRequest<'a> {
    pub username: &'a str,
    pub password: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub otp: Option<&'a str>,
    pub public_key: &'a str,
    pub name: &'a str,
}

/// `POST /session` 요청 (로그인). 비밀번호가 들어 있으므로 보낸 뒤 바로 지운다.
#[derive(Serialize)]
pub struct SessionRequest<'a> {
    pub username: &'a str,
    pub password: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub otp: Option<&'a str>,
}

/// 로그인 응답. `session`(`sgs_…`)은 메모리에만 둔다.
#[derive(Deserialize, Default)]
#[serde(default)]
pub struct SessionAccepted {
    pub session: Option<String>,
    pub expires_in: Option<u64>,
}

/// `POST /stacks`, `/stacks/remove`, `/stacks/redeploy` 요청. 관리 세션으로 보낸다.
/// 제외·재배포에는 `name` 만 보낸다.
#[derive(Serialize)]
pub struct StackRequest<'a> {
    pub name: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub repo: Option<&'a str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub branch: Option<&'a str>,
}

/// `GET /repos` — 서버 토큰 주인의 저장소·브랜치 목록.
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct RepoList {
    pub fetched_at: Option<String>,
    pub owner: Option<String>,
    /// `unavailable`(GitHub 조회 실패) / `not_ready`(아직 받아 온 적 없음).
    pub error: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub repos: Vec<Repo>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Repo {
    #[serde(deserialize_with = "nd")]
    pub name: String,
    #[serde(deserialize_with = "nd")]
    pub full_name: String,
    #[serde(deserialize_with = "nd")]
    pub private: bool,
    pub default_branch: Option<String>,
    pub pushed_at: Option<String>,
    pub description: Option<String>,
    /// 기본 브랜치가 맨 앞. `None` 이면 서버가 이 저장소의 브랜치를 읽지 못한 것이다.
    pub branches: Option<Vec<String>>,
    /// 이 저장소로 이미 등록된 스택.
    #[serde(deserialize_with = "nd")]
    pub stacks: Vec<RepoStack>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct RepoStack {
    #[serde(deserialize_with = "nd")]
    pub name: String,
    pub branch: Option<String>,
}

#[derive(Deserialize, Default)]
#[serde(default)]
pub struct EnrollAccepted {
    pub status: Option<String>,
    pub principal: Option<String>,
    pub fingerprint: Option<String>,
    pub token: Option<String>,
    /// `"pending"` 이면 서버에서 승인해야 키와 토큰이 통한다 (명세 5절).
    pub approval: Option<String>,
}

#[derive(Deserialize, Default)]
#[serde(default)]
pub struct ErrorBody {
    pub error: Option<String>,
}

#[cfg(test)]
mod tests {
    use super::*;

    const EXAMPLES: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/../docs/examples/");

    fn example(name: &str) -> String {
        std::fs::read_to_string(format!("{EXAMPLES}{name}")).unwrap()
    }

    #[test]
    fn status_example() {
        let s: Status = serde_json::from_str(&example("status.json")).unwrap();
        assert_eq!(s.mode, Mode::Observe);
        assert_eq!(s.stacks.len(), 4);
        assert_eq!(s.stacks[0].name, "shop");
        assert_eq!(s.stacks[0].signature.status, SigStatus::Valid);
        assert!(s.stacks[0].signature.kind.is_some());
        assert_eq!(s.stacks[0].state, StackState::Deploying);
        assert!(s.stacks[2].deployed_commit.is_some());
        assert_eq!(s.stacks[2].state, StackState::Idle);
        assert_eq!(s.containers.as_ref().unwrap().running, Some(17));
        let host = s.host.unwrap();
        assert_eq!(host.disk.len(), 3);
        assert_eq!(host.ups.unwrap().status, UpsStatus::Online);
        assert_eq!(s.backups["shop-db"].last_result, BackupResult::Ok);
    }

    #[test]
    fn other_examples() {
        let e: EventBatch = serde_json::from_str(&example("events.json")).unwrap();
        assert_eq!(e.cursor.as_deref(), Some("000004"));
        assert_eq!(e.events[0].kind, "signature_rejected");
        assert_eq!(e.events[0].severity, Severity::Warning);
        assert_eq!(e.events[0].extra_str("stack"), Some("blog"));
        let first: EventBatch = serde_json::from_str(&example("events-first-connect.json")).unwrap();
        assert!(first.events.is_empty() && first.cursor.is_some());
        let added: EventBatch = serde_json::from_str(&example("events-signer-added.json")).unwrap();
        assert_eq!(added.events[0].severity, Severity::Critical);
        assert!(added.events[0].extra_str("fingerprint").unwrap().starts_with("SHA256:"));
        let _: SignerList = serde_json::from_str(&example("signers.json")).unwrap();
        let _: DeployList = serde_json::from_str(&example("deploys.json")).unwrap();
    }

    #[test]
    fn v04_deploy_fields() {
        let s: Status = serde_json::from_str(
            r#"{"stacks":[{"name":"shop","mode":"enforce","state":"skipped","deploying":true,"waiting_ci":"pending",
                "last_deploy":{"id":"1797668201-shop","commit":"30ee","result":"failed","failed_step":"헬스체크",
                               "reason":"헬스체크 단계 실패","finished_at":"2026-12-19T08:17:14Z"}},
               {"name":"old","last_deploy":null,"deploying":null,"waiting_ci":null}]}"#,
        )
        .unwrap();
        let st = &s.stacks[0];
        assert_eq!((st.mode, st.state, st.deploying), (Mode::Enforce, StackState::Skipped, true));
        assert_eq!(st.waiting_ci.as_deref(), Some("pending"));
        let ld = st.last_deploy.as_ref().unwrap();
        assert_eq!((ld.result, ld.failed_step.as_deref()), (DeployResult::Failed, Some("헬스체크")));
        assert!(s.stacks[1].last_deploy.is_none() && !s.stacks[1].deploying);
        let d: DeployList = serde_json::from_str(
            r#"{"deploys":[{"id":"a","result":"skipped","signer":"alice","reason":"CI 실패 (ci.yml)","manual":true,
                "steps":[{"name":"이미지 빌드","seconds":95,"ok":true},{"name":"헬스체크","seconds":150.5,"ok":false},{"name":"?"}]},
               {"id":"b","result":"observed","steps":null,"manual":null}]}"#,
        )
        .unwrap();
        assert_eq!(d.deploys[0].result, DeployResult::Skipped);
        assert_eq!(d.deploys[0].steps.len(), 3);
        assert_eq!(d.deploys[0].steps[1].ok, Some(false));
        assert_eq!(d.deploys[0].steps[2].seconds, None);
        assert!(d.deploys[0].manual && !d.deploys[1].manual && d.deploys[1].steps.is_empty());
    }

    #[test]
    fn unknown_values_are_not_errors() {
        let s: Status = serde_json::from_str(
            r#"{"mode":"shadow","새필드":1,"stacks":[{"name":"x","state":"deploying","ci":null,
                "signature":{"status":"revoked","kind":"x509"},"in_sync":null}],
                "host":{"ups":null,"updates":null,"disk":null},"containers":null,"backups":null}"#,
        )
        .unwrap();
        assert_eq!(s.mode, Mode::Unknown);
        assert_eq!(s.stacks[0].state, StackState::Deploying);
        assert_eq!(s.stacks[0].signature.status, SigStatus::Unknown);
        assert_eq!(s.stacks[0].signature.kind, Some(SigKind::Unknown));
        assert_eq!(s.stacks[0].ci.state, CiState::Unknown);
        let e: Event = serde_json::from_str(r#"{"id":"000009","type":"deploy_started","severity":"fatal","title":"t"}"#).unwrap();
        assert_eq!(e.severity, Severity::Unknown);
        assert_eq!(e.kind, "deploy_started");
        // 저장했다가 다시 읽어도 같다.
        let back: Event = serde_json::from_str(&serde_json::to_string(&e).unwrap()).unwrap();
        assert_eq!(back.id, "000009");
    }

    #[test]
    fn v05_remote_stacks() {
        let s: Status = serde_json::from_str(
            r#"{"remote_stacks":{"enabled":true,"owner":"octocat","templates":["compose"]},
                "stacks":[{"name":"myapp","state":"waiting_repo","managed":true,"deploy_key":"ssh-ed25519 AAAA signet"},
                          {"name":"shop","state":"idle"}]}"#,
        )
        .unwrap();
        assert!(s.remote_stacks.enabled && s.remote_stacks.owner.as_deref() == Some("octocat"));
        assert_eq!(s.stacks[0].state, StackState::WaitingRepo);
        assert!(s.stacks[0].managed && s.stacks[0].deploy_key.is_some());
        assert!(!s.stacks[1].managed && s.stacks[1].deploy_key.is_none());
        // 예전 서버의 응답에는 이 항목이 없다: 기능을 숨긴다.
        let old: Status = serde_json::from_str(r#"{"stacks":[]}"#).unwrap();
        assert!(!old.remote_stacks.enabled);
        let rm = StackRequest { name: "myapp", repo: None, branch: None };
        assert_eq!(serde_json::to_string(&rm).unwrap(), r#"{"name":"myapp"}"#);
        let login = SessionRequest { username: "u", password: "p", otp: None };
        assert!(!serde_json::to_string(&login).unwrap().contains("otp"));
    }

    #[test]
    fn v05_repos() {
        let r: RepoList = serde_json::from_str(
            r#"{"fetched_at":"2026-12-19T10:13:26Z","owner":"octocat","error":null,"repos":[
                {"name":"shop","full_name":"octocat/shop","private":true,"default_branch":"main","branches":null,
                 "stacks":[{"name":"shop","branch":"main"},{"name":"shop-dev","branch":"dev"}]},
                {"name":"wiki","full_name":"octocat/wiki","private":false,"branches":["main"],"stacks":[]}]}"#,
        )
        .unwrap();
        assert!(r.error.is_none() && r.repos.len() == 2);
        assert!(r.repos[0].private && r.repos[0].branches.is_none() && r.repos[0].stacks[1].branch.as_deref() == Some("dev"));
        assert_eq!(r.repos[1].branches.as_deref(), Some(&["main".to_string()][..]));
        let s: Status = serde_json::from_str(r#"{"stacks":[{"name":"shop","url":"https://shop.example.com","hosts":["shop.example.com","media.shop.example.com"]},{"name":"x","hosts":null}]}"#).unwrap();
        assert_eq!(s.stacks[0].hosts.len(), 2);
        assert!(s.stacks[1].url.is_none() && s.stacks[1].hosts.is_empty());
    }

    #[test]
    fn enroll_request_omits_otp() {
        let r = EnrollRequest { username: "u", password: "p", otp: None, public_key: "ssh-ed25519 AAAA", name: "dev-pc" };
        assert!(!serde_json::to_string(&r).unwrap().contains("otp"));
    }
}

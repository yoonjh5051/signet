//! 서버 API가 주는 응답의 형식 (docs/ops-api-spec.md).
//!
//! 지킬 것: 모르는 필드는 무시하고, 모르는 enum 값은 `Unknown` 으로 받고,
//! `null` 이 올 수 있는 값은 `Option` 으로 받는다. `id`·`cursor` 는 문자열이다.

use std::collections::BTreeMap;

use serde::{Deserialize, Deserializer, Serialize};
use serde_json::Value;

use crate::util::{fmt_local_str, short_hash};

/// `null` 이 와도 기본값으로 받는다.
fn nd<'de, D, T>(d: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: Default + Deserialize<'de>,
{
    Ok(Option::<T>::deserialize(d)?.unwrap_or_default())
}

fn yes() -> bool {
    true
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
open_enum!(StackState { Idle, Pending, Deploying, Failed, Rejected, Skipped, WaitingRepo, Paused, WaitingApproval });
open_enum!(UpsStatus { Online, OnBattery });
open_enum!(BackupResult { Ok, Stale });
open_enum!(Severity { Info, Warning, Critical });
open_enum!(DeployResult { Observed, Succeeded, Failed, Rejected, Skipped });

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Status {
    pub generated_at: Option<String>,
    pub server_version: Option<ServerVersion>,
    /// 서버마다 고정된 식별자 (v0.10). 설치할 때 만든 값이다.
    pub server_id: Option<String>,
    /// 서버 설정에 적은 표시용 이름 (v0.10).
    pub server_name: Option<String>,
    /// 이 서버가 원격 되돌리기를 받는지 (v0.10).
    #[serde(deserialize_with = "nd")]
    pub remote_rollback: bool,
    #[serde(deserialize_with = "nd")]
    pub mode: Mode,
    /// 앱에서 스택을 추가·제외할 수 있는지와 그 범위 (v0.5).
    #[serde(deserialize_with = "nd")]
    pub remote_stacks: RemoteStacks,
    #[serde(deserialize_with = "nd")]
    pub stacks: Vec<Stack>,
    /// 서버의 GitHub 토큰 상태. 토큰을 두지 않은 서버는 없다 (v0.11).
    pub github: Option<GithubStatus>,
    pub containers: Option<Containers>,
    pub host: Option<Host>,
    #[serde(deserialize_with = "nd")]
    pub backups: BTreeMap<String, Backup>,
}

impl Status {
    /// 일시정지·승인·되돌리기 요청을 받는 서버인가 (0.10 부터).
    /// 예전 서버에는 그 버튼을 내놓지 않는다.
    pub fn has_controls(&self) -> bool {
        self.server_version.as_ref().and_then(|v| v.version.as_deref()).and_then(parse_version).is_some_and(|v| v >= (0, 10))
    }

    /// 스택 추가·제외에 서명한 승인을 받고, 제외하면서 컨테이너와 폴더를 정리해 주는 서버인가 (0.16 부터).
    /// 예전 서버에는 승인을 붙이지 않고 정리하는 선택도 내놓지 않는다(받지 않는 것을 고르게 하지 않는다).
    pub fn signed_stacks(&self) -> bool {
        self.server_version.as_ref().and_then(|v| v.version.as_deref()).and_then(parse_version).is_some_and(|v| v >= (0, 16))
    }
}

/// `"0.10.0"` → `(0, 10)`. 앞의 두 숫자만 본다.
fn parse_version(v: &str) -> Option<(u32, u32)> {
    let mut it = v.trim().trim_start_matches('v').split('.');
    let major = it.next()?.parse().ok()?;
    let minor = it.next()?.parse().ok()?;
    Some((major, minor))
}

/// 원격 스택 추가 설정. 범위는 서버가 정하고 앱은 보여 주기만 한다.
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct RemoteStacks {
    /// 서버가 이 값을 주었는가. 관리자가 아닌 계정의 조회 토큰에는 주지 않는다(0.13, 명세 3.1).
    /// `/status` 의 `github` 도 같이 빠지므로, `github` 가 없는 이유를 이것으로 가른다.
    #[serde(default = "yes")]
    pub given: bool,
    #[serde(deserialize_with = "nd")]
    pub enabled: bool,
    /// 추가할 수 있는 저장소의 소유자.
    pub owner: Option<String>,
    /// 토큰 소유자와 서버 설정에 적은 조직 전체 (v0.10).
    #[serde(deserialize_with = "nd")]
    pub owners: Vec<String>,
    /// 그중 관리 화면에서 더한 것. 이것만 지울 수 있다 (나머지는 토큰 소유자와 서버 설정에 적힌 것).
    #[serde(deserialize_with = "nd")]
    pub owners_added: Vec<String>,
    #[serde(deserialize_with = "nd")]
    pub templates: Vec<String>,
}

/// `/status` 의 `github` (v0.11).
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct GithubStatus {
    /// `ok` / `rejected`(만료·폐기) / `invalid`(토큰 파일 형식 오류).
    pub token: Option<String>,
    pub since: Option<String>,
    /// 토큰에 있는 필요 없는 권한의 이름들. 없으면 빈 목록, 아직 보지 않았으면 `None`.
    pub excess: Option<Vec<String>>,
    /// `fine-grained` / `classic`.
    pub kind: Option<String>,
    pub expires: Option<String>,
    pub checked_at: Option<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct ServerVersion {
    /// `"0.10.0"` 같은 버전 (v0.9).
    pub version: Option<String>,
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
    /// 저장소가 GitHub 밖에 있으면 그 호스트(`git.example.com`, 포트가 다르면 `:2222`). GitHub 이면 없다 (v0.13).
    pub host: Option<String>,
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
    /// 표시용 묶음 이름 (v0.10).
    pub group: Option<String>,
    /// 이 스택에 허용된 서명자. 없으면 제한이 없다 (v0.10).
    pub signers: Option<Vec<String>>,
    /// 일시정지한 스택이면 누가 언제 왜 멈췄는지 (v0.10).
    pub paused: Option<Paused>,
    /// 승인을 받는 스택이면 그 상태. 승인을 받지 않는 스택은 없다 (v0.10).
    pub approval: Option<Approval>,
    /// 되돌릴 수 있는 배포본, 최근 것부터. 원격 되돌리기를 켠 서버만 준다 (v0.10).
    #[serde(deserialize_with = "nd")]
    pub rollback_to: Vec<RollbackTarget>,
    /// 마지막 커밋이 배포본에서 이어지지 않아 거부된 상태 (v0.14). 서명한 승인으로 이어 받을 수 있다.
    /// 이어 받지 못하는 서버이거나 그런 상태가 아니면 없다.
    pub history_blocked: Option<HistoryBlocked>,
    /// 서버가 새 커밋을 받지 못하고 있으면 언제부터, 왜 그런지 (0.15.6). 그동안 마지막 커밋과 상태는 그전에 받은 것이다.
    pub watch_error: Option<WatchError>,
}

/// `stacks[].watch_error` (0.15.6).
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct WatchError {
    pub since: Option<String>,
    pub reason: Option<String>,
}

/// `stacks[].history_blocked` (v0.14, 명세 6.15).
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct HistoryBlocked {
    /// 거부된 마지막 커밋. 이어 받기 승인의 대상이다.
    pub commit: Option<String>,
    /// 지금 배포본.
    pub deployed: Option<String>,
    /// 이미 이어 받기를 승인한 서명자. 배포 프로세스가 다음 주기에 배포한다.
    pub accepted_by: Option<String>,
}

impl Stack {
    /// 화면에 보이는 저장소 이름. GitHub 밖의 저장소면 호스트를 앞에 붙인다(`git.example.com/me/wiki`).
    pub fn repo_label(&self) -> String {
        let repo = self.repo.as_deref().unwrap_or("?");
        match self.host.as_deref().filter(|h| !h.is_empty()) {
            Some(h) => format!("{h}/{repo}"),
            None => repo.to_string(),
        }
    }

    /// 저장소가 GitHub 에 있는지(`host` 가 없다).
    pub fn on_github(&self) -> bool {
        self.host.as_deref().is_none_or(str::is_empty)
    }
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Paused {
    pub by: Option<String>,
    pub at: Option<String>,
    pub reason: Option<String>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct Approval {
    /// 지금 마지막 커밋을 올리려면 승인이 필요한가. `scope` 가 `merges` 면 GitHub 병합으로 받은 커밋일 때만 true 다.
    #[serde(deserialize_with = "nd")]
    pub required: bool,
    /// (v0.15) `all`(모든 배포) / `merges`(GitHub 병합으로 받은 배포만). 옛 서버는 보내지 않는다(그때는 `all`).
    pub scope: Option<String>,
    /// `pending` / `approved` / `rejected`. 기다리는 것이 없으면 없다.
    pub state: Option<String>,
    pub commit: Option<String>,
    pub since: Option<String>,
    pub by: Option<String>,
    /// 승인할 수 있는 계정. 없으면 `admin` 역할 전부다.
    pub approvers: Option<Vec<String>>,
}

impl Approval {
    /// 승인을 기다리는 커밋.
    pub fn pending_commit(&self) -> Option<&str> {
        self.commit.as_deref().filter(|_| self.state.as_deref() == Some("pending"))
    }

    /// GitHub 병합으로 받은 배포만 승인을 받는 스택인가.
    pub fn merges_only(&self) -> bool {
        self.scope.as_deref() == Some("merges")
    }
}

/// 이 계정이 그 스택의 배포를 승인할 수 있는가 (명세 6.11).
/// 승인자를 적어 둔 스택은 거기 있는 `deployer` 이상의 계정, 아니면 `admin` 이다.
/// 역할을 모르면(예전 서버) 막지 않는다. 판단은 항상 서버가 한다.
pub fn may_approve(approvers: Option<&[String]>, account: Option<&str>, role: Option<&str>) -> bool {
    let Some(role) = role else { return true };
    match approvers.filter(|a| !a.is_empty()) {
        Some(list) => matches!(role, "deployer" | "admin") && account.is_some_and(|a| list.iter().any(|x| x == a)),
        None => role == "admin",
    }
}

#[derive(Deserialize, Clone, Debug, Default, PartialEq)]
#[serde(default)]
pub struct RollbackTarget {
    #[serde(deserialize_with = "nd")]
    pub commit: String,
    pub subject: Option<String>,
    pub finished_at: Option<String>,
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
    /// 서명은 유효하지만 이 스택에 허용되지 않은 서명자일 때의 이유 (v0.10).
    pub note: Option<String>,
    /// 서명 말고 다른 근거로 받았으면 그 방식 (v0.14). `merge`: GitHub 병합 커밋을 서버가 다시 계산해 확인했다.
    pub via: Option<String>,
    /// `via` 가 `merge` 일 때 합친 두 커밋. `principal`·`fingerprint` 는 `head`(보통 PR 의 마지막 커밋)의 서명이다.
    pub merge: Option<MergeParents>,
}

impl Signature {
    /// GitHub 병합 커밋을 서버가 다시 계산해 받은 것인가.
    pub fn is_merge(&self) -> bool {
        self.via.as_deref() == Some("merge")
    }
}

/// `signature.merge` (v0.14): 병합 커밋의 첫 부모(`base`)와 둘째 부모(`head`).
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct MergeParents {
    pub base: Option<String>,
    pub head: Option<String>,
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
    /// 이 시간 안에 새 백업이 있어야 한다 (서버 설정, 0.15.5 부터 준다).
    pub max_age_hours: Option<f64>,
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
    /// 승인한 계정과 길(`session`·`web`·`server`). 승인을 받은 배포에만 있다 (v0.10).
    pub approved_by: Option<String>,
    pub approved_via: Option<String>,
    /// 이전 배포본으로 되돌린 배포 (v0.10).
    #[serde(deserialize_with = "nd")]
    pub rollback: bool,
    pub rollback_by: Option<String>,
}

impl Deploy {
    /// 서버가 로그의 앞을 잘라 보냈으면 그것을 알리는 텍스트. 서버는 끝의 60,000 바이트까지만 보낸다.
    pub fn log_cut(&self) -> Option<String> {
        const KEEP: usize = 60_000;
        self.log.as_deref().filter(|l| l.len() >= KEEP).map(|_| format!("로그가 길어 끝부분 60KB만 있습니다. 전체는 서버의 /var/lib/signet/state/deploy-logs/{}.log 에 있습니다.", self.id))
    }

    /// 파일로 내보낼 텍스트. 앞이 잘린 로그면 첫 줄에 그렇게 적는다.
    pub fn log_file_text(&self) -> Option<String> {
        let log = self.log.as_deref()?;
        Some(match self.log_cut() {
            Some(note) => format!("[{note}]\n{log}"),
            None => log.to_string(),
        })
    }

    /// 로그를 내보낼 파일의 이름: `스택_날짜_시각_커밋.log`. 파일 이름에 쓸 수 있는 글자만 남긴다.
    pub fn log_file_name(&self) -> String {
        let at = self.finished_at.as_deref().or(self.started_at.as_deref()).map(|t| fmt_local_str(t).replace(' ', "_")).unwrap_or_default();
        let parts = [self.stack.as_deref().unwrap_or("deploy"), at.as_str(), short_hash(self.commit.as_deref().unwrap_or(""))];
        let clean = |s: &str| -> String { s.chars().filter(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.')).take(64).collect() };
        let name: Vec<String> = parts.iter().map(|p| clean(p)).filter(|p| !p.is_empty()).collect();
        format!("{}.log", name.join("_"))
    }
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
    /// 승인을 기다리는 키 (v0.9, `account`·`ip`·`replaces` 는 v0.11).
    #[serde(deserialize_with = "nd")]
    pub pending: Vec<PendingSigner>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct PendingSigner {
    #[serde(deserialize_with = "nd")]
    pub principal: String,
    #[serde(deserialize_with = "nd")]
    pub fingerprint: String,
    pub requested_at: Option<String>,
    /// 요청한 계정.
    pub account: Option<String>,
    pub ip: Option<String>,
    /// 같은 이름의 기기가 이미 있다. 승인하면 그 기기는 조회가 끊긴다.
    pub replaces: Option<bool>,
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

/// 이벤트 번호 `a` 가 `b` 보다 뒤인가. 번호는 0 을 채운 6자리로 오지만 999999 를 넘으면 자리가 늘어난다.
/// 문자열 그대로 비교하면 "1000000" 이 "999999" 보다 앞이 되므로, 앞의 0 을 떼고 자리 수부터 본다.
pub fn event_after(a: &str, b: &str) -> bool {
    let (a, b) = (a.trim_start_matches('0'), b.trim_start_matches('0'));
    (a.len(), a) > (b.len(), b)
}

/// 이벤트 하나. 종류마다 덧붙는 필드는 `extra` 에 그대로 담는다.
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

    /// 이 필드가 그 값인가. 서버가 필드를 주지 않았으면(옛 서버) 가려낼 수 없으므로 맞는 것으로 본다.
    pub fn is_about(&self, key: &str, value: &str) -> bool {
        self.extra_str(key).is_none_or(|v| v == value)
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
    /// 이미 허용된 키로 토큰을 다시 받을 때만: 그 키로 서명한 `token_renew` 승인 (v0.13).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub approval: Option<&'a Value>,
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
    /// 로그인한 계정과 역할(`viewer`·`deployer`·`admin`) (v0.10).
    pub account: Option<String>,
    pub role: Option<String>,
    /// 그 역할로 되는 일. 예전 서버는 주지 않는다: 그때는 전부 되는 것으로 본다.
    pub can: Option<Can>,
    /// OTP 필수인 서버에서 OTP 가 없는 계정의 세션이다. 자기 OTP 켜기·비밀번호·`GET /manage/me` 만 된다 (v0.12).
    pub otp_setup_required: Option<bool>,
}

/// 역할로 되는 일. 서버가 적지 않은 항목은 되는 것으로 본다. 판단은 항상 서버가 한다.
#[derive(Deserialize, Clone, Copy, Debug, PartialEq)]
#[serde(default)]
pub struct Can {
    #[serde(deserialize_with = "nd_true")]
    pub signer: bool,
    #[serde(deserialize_with = "nd_true")]
    pub redeploy: bool,
    #[serde(deserialize_with = "nd_true")]
    pub stacks: bool,
}

impl Default for Can {
    fn default() -> Self {
        Can { signer: true, redeploy: true, stacks: true }
    }
}

/// `null` 이 오면 true 로 받는다.
fn nd_true<'de, D: Deserializer<'de>>(d: D) -> Result<bool, D::Error> {
    Ok(Option::<bool>::deserialize(d)?.unwrap_or(true))
}

/// 관리 세션으로 보내는 스택 요청. 요청마다 쓰는 항목만 채운다.
///
/// - `/stacks`: `name`, `repo`, `branch`
/// - `/stacks/remove`, `/stacks/redeploy`, `/stacks/resume`: `name`
/// - `/stacks/pause`: `name`, `reason`(선택)
/// - `/stacks/rollback`: `name`, `commit`
/// - `/deploys/approve`: `name`, `commit`, `action`(`approve`·`reject`)
/// - `/stacks/accept-history`: `name`, `commit`, `approval` (v0.14, 서명한 승인 `history_accept`)
#[derive(Serialize, Default)]
pub struct StackRequest<'a> {
    pub name: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub repo: Option<&'a str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub branch: Option<&'a str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<&'a str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub commit: Option<&'a str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub action: Option<&'a str>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub approval: Option<&'a serde_json::Value>,
    /// 제외하면서 정리할 것: `none`·`containers`·`all` (서버 0.16).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cleanup: Option<&'a str>,
}

/// 스택 추가 승인의 대상: `<스택>:<소유자/저장소>:<브랜치>` (명세 6.3, 서버 0.16).
pub fn stack_add_target(stack: &str, repo: &str, branch: &str) -> String {
    format!("{stack}:{repo}:{branch}")
}

/// 스택 제외 승인의 대상: `<스택>:<정리할 것>` (명세 6.4, 서버 0.16). 무엇을 정리할지도 서명에 들어간다.
pub fn stack_remove_target(stack: &str, cleanup: &str) -> String {
    format!("{stack}:{cleanup}")
}

/// 이력 이어 받기 승인의 대상: `<스택>:<마지막 커밋>` (명세 6.15).
pub fn history_target(stack: &str, commit: &str) -> String {
    format!("{stack}:{commit}")
}

/// `GET /repos` — 서버 토큰 소유자의 저장소·브랜치 목록.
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
    /// `"pending"` 이면 서버에서 승인해야 키와 토큰을 쓸 수 있다 (명세 5절).
    pub approval: Option<String>,
    /// 같은 이름의 기기가 이미 있다. 이 키가 허용되면 그 기기는 조회가 끊긴다 (v0.11).
    pub replaces: Option<bool>,
}

/// `POST /signers/check` 요청 — 등록 전에 기기 이름이 쓰이는지 묻는다 (명세 5.1).
/// 비밀번호만 본다. OTP 는 바로 이어지는 등록에 써야 해서 보내지 않는다.
#[derive(Serialize)]
pub struct NameCheckRequest<'a> {
    pub username: &'a str,
    pub password: &'a str,
    pub name: &'a str,
    pub public_key: &'a str,
}

/// `POST /signers/check` 응답.
#[derive(Deserialize, Default, Debug)]
#[serde(default)]
pub struct NameCheck {
    pub name: Option<String>,
    /// 그 이름의 기기나 서명 키가 이미 있다.
    pub in_use: Option<bool>,
    /// 그 이름으로 승인을 기다리는 키가 있다.
    pub pending: Option<bool>,
    /// 보낸 공개 키가 이미 허용된 키다 (토큰만 다시 받는 등록).
    pub same_key: Option<bool>,
    /// 그 키가 등록된 이름. 이 이름으로만 토큰을 다시 받는다 (0.15.6).
    pub key_name: Option<String>,
    /// 토큰을 다시 받을 때 승인에 적을 서버 식별자 (v0.13).
    pub server_id: Option<String>,
}

impl NameCheck {
    /// 등록하면 다른 기기의 조회가 끊기는가. 같은 키를 다시 등록하는 것이면 묻지 않는다.
    pub fn would_replace(&self) -> bool {
        self.in_use == Some(true) && self.same_key != Some(true)
    }
}

// ───────────────────────── 관리 (명세 6.14, v0.12) ─────────────────────────

/// `GET /manage/me`.
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct ManageMe {
    pub account: Option<String>,
    pub role: Option<String>,
    /// 이 세션이 OTP 로 로그인한 것인가.
    #[serde(deserialize_with = "nd")]
    pub otp: bool,
    /// 서버가 OTP 를 필수로 두었는가.
    #[serde(deserialize_with = "nd")]
    pub otp_required: bool,
    /// 계정에 OTP 가 켜져 있는가.
    #[serde(deserialize_with = "nd")]
    pub otp_set: bool,
    /// 이 계정에 보이는 저장소. `None` 이면 전부.
    pub repos: Option<Vec<String>>,
    #[serde(deserialize_with = "nd")]
    pub can: ManageCan,
    /// 서버가 앱의 관리 요청을 받는가 (`[ops] remote_admin`).
    pub remote_admin: Option<bool>,
    pub rollback: Option<bool>,
    /// 승인에 서명할 때 `server:` 줄에 넣는다.
    pub server_id: Option<String>,
}

impl ManageMe {
    /// OTP 필수인 서버에 OTP 없이 로그인한 세션인가. 그 세션은 OTP 를 켜고 비밀번호를 바꾸는 일만 된다.
    pub fn setup_only(&self) -> bool {
        self.otp_required && !self.otp
    }
}

impl ManageMe {
    /// 계정·GitHub·키·설정을 관리할 수 있는가.
    pub fn is_admin(&self) -> bool {
        self.can.accounts && self.remote_admin != Some(false)
    }
}

#[derive(Deserialize, Clone, Copy, Debug, Default, PartialEq)]
#[serde(default)]
pub struct ManageCan {
    #[serde(deserialize_with = "nd")]
    pub redeploy: bool,
    #[serde(deserialize_with = "nd")]
    pub stacks: bool,
    #[serde(deserialize_with = "nd")]
    pub accounts: bool,
}

/// `GET /manage/accounts` (admin).
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct AccountList {
    #[serde(deserialize_with = "nd")]
    pub accounts: Vec<AccountInfo>,
    pub max: Option<u32>,
}

#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct AccountInfo {
    #[serde(deserialize_with = "nd")]
    pub name: String,
    pub role: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub otp: bool,
    /// 보이는 저장소. `None` 이면 전부.
    pub repos: Option<Vec<String>>,
    pub created_at: Option<String>,
    /// 로그인한 그 계정이다.
    #[serde(deserialize_with = "nd")]
    pub me: bool,
}

/// `GET /manage/settings` (admin).
#[derive(Deserialize, Clone, Copy, Debug, Default, PartialEq)]
#[serde(default)]
pub struct ManageSettings {
    /// 서명 키 등록 시 관리자 승인. 서버 0.13 부터 항상 켜져 있고 끌 수 없다(화면에 보이지 않는다).
    #[serde(deserialize_with = "nd")]
    pub signer_approval: bool,
    /// OTP 필수.
    #[serde(deserialize_with = "nd")]
    pub require_otp: bool,
}

/// `POST /manage/otp` `{"op": "begin"}` 의 응답. `qr` 은 0/1 문자열의 줄들이다.
#[derive(Deserialize, Clone, Debug, Default)]
#[serde(default)]
pub struct OtpBegin {
    pub secret: Option<String>,
    pub uri: Option<String>,
    #[serde(deserialize_with = "nd")]
    pub qr: Vec<String>,
}

/// 서명한 승인에서 서명하는 내용 (명세 6.14). 여섯 줄이고 마지막 줄 뒤에도 줄바꿈이 있다.
pub fn approval_payload(server: &str, action: &str, target: &str, nonce: &str, expires: &str) -> String {
    format!("signet-approve v1\nserver: {server}\naction: {action}\ntarget: {target}\nnonce: {nonce}\nexpires: {expires}\n")
}

/// 승인 서명에 쓰는 네임스페이스. 커밋 서명(`git`)과 섞이지 않게 따로 둔다.
pub const APPROVE_NAMESPACE: &str = "signet-approve";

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
    fn deploy_log_file() {
        let mut d = Deploy { id: "17-shop".into(), stack: Some("shop/../x".into()), commit: Some("60429d8202570a9c".into()), finished_at: Some("2026-12-31T06:40:59Z".into()), log: Some("가\n끝\n".into()), ..Default::default() };
        let name = d.log_file_name();
        assert!(name.starts_with("shop..x_20") && name.ends_with("_60429d8.log"), "{name}");
        assert!(!name.contains(['/', '\\', ':', ' ']), "{name}");
        assert_eq!(d.log_file_text().as_deref(), Some("가\n끝\n"));
        d.log = Some("x".repeat(60_000));
        assert!(d.log_file_text().unwrap().starts_with("[로그가 길어"));
        assert_eq!(Deploy::default().log_file_name(), "deploy.log");
        assert_eq!(Deploy::default().log_file_text(), None);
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
        assert_eq!(s.backups["shop-db"].max_age_hours, Some(26.0));
        assert!(s.stacks.iter().all(Stack::on_github));
        assert_eq!(s.stacks[0].repo_label(), "octocat/shop");
    }

    #[test]
    fn stack_host() {
        let s: Status = serde_json::from_str(
            r#"{"stacks":[{"name":"wiki","repo":"me/wiki","host":"git.example.com:2222"},{"name":"b","repo":"me/b","host":null}]}"#,
        )
        .unwrap();
        assert_eq!((s.stacks[0].repo_label().as_str(), s.stacks[0].on_github()), ("git.example.com:2222/me/wiki", false));
        assert_eq!((s.stacks[1].repo_label().as_str(), s.stacks[1].on_github()), ("me/b", true));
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
    fn event_numbers_compare_as_numbers() {
        assert!(event_after("000010", "000009"));
        assert!(event_after("1000000", "999999"));
        assert!(!event_after("999999", "1000000"));
        assert!(!event_after("000009", "000009"));
        assert!(event_after("000001", ""));
        assert!(!event_after("000000", ""));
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
        assert!(s.remote_stacks.given && !old.remote_stacks.given);
        let rm = StackRequest { name: "myapp", ..Default::default() };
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
    fn v010_controls() {
        let s: Status = serde_json::from_str(&example("status-approval.json")).unwrap();
        assert!(s.remote_rollback);
        let st = &s.stacks[0];
        assert_eq!(st.state, StackState::WaitingApproval);
        let ap = st.approval.as_ref().unwrap();
        assert!(ap.required && ap.by.is_none() && !ap.merges_only());
        assert_eq!(ap.pending_commit(), Some("41d07e3c1111111111111111111111111111111a"));
        let m: Approval = serde_json::from_str(r#"{"required":false,"scope":"merges","state":null,"approvers":null}"#).unwrap();
        assert!(m.merges_only() && !m.required && m.pending_commit().is_none());
        assert_eq!(ap.approvers.as_deref(), Some(&["alice".to_string()][..]));
        assert_eq!(st.rollback_to.len(), 1);
        assert!(st.rollback_to[0].commit.starts_with("9f2c1ab7") && st.rollback_to[0].subject.is_some());

        let s: Status = serde_json::from_str(
            r#"{"server_id":"0123456789abcdef0123456789abcdef","server_name":"web-1","server_version":{"version":"0.10.0"},
                "remote_stacks":{"enabled":true,"owner":"octocat","owners":["octocat","acme"]},
                "stacks":[{"name":"shop","state":"paused","group":"prod","signers":["alice"],
                           "paused":{"by":"alice","at":"2026-12-21T02:10:04Z","reason":"DB 점검"},
                           "approval":{"required":true,"state":"approved","commit":"aa","by":"alice","approvers":null},
                           "signature":{"status":"untrusted","principal":"bob","note":"이 스택에 허용되지 않은 서명자"},
                           "rollback_to":null},
                          {"name":"old"}]}"#,
        )
        .unwrap();
        assert!(s.has_controls() && !s.remote_rollback);
        assert_eq!(s.server_name.as_deref(), Some("web-1"));
        assert_eq!(s.remote_stacks.owners.len(), 2);
        let st = &s.stacks[0];
        assert_eq!(st.state, StackState::Paused);
        assert_eq!(st.paused.as_ref().unwrap().reason.as_deref(), Some("DB 점검"));
        // 이미 승인된 커밋은 기다리는 것이 아니다.
        assert!(st.approval.as_ref().unwrap().pending_commit().is_none());
        assert!(st.signature.note.is_some() && st.signature.principal.as_deref() == Some("bob"));
        assert!(st.rollback_to.is_empty());
        let old = &s.stacks[1];
        assert!(old.paused.is_none() && old.approval.is_none() && old.signers.is_none() && old.group.is_none());

        // 예전 서버: 버전이 없거나 0.9 면 새 버튼을 내놓지 않는다.
        for body in [r#"{"stacks":[]}"#, r#"{"server_version":{"version":"0.9.0"}}"#, r#"{"server_version":{"version":"?"}}"#] {
            assert!(!serde_json::from_str::<Status>(body).unwrap().has_controls());
        }
        assert_eq!(parse_version("1.2.3"), Some((1, 2)));

        let e: EventBatch = serde_json::from_str(&example("events-stack-paused.json")).unwrap();
        assert_eq!(e.events[0].kind, "stack_paused");
        assert_eq!(e.events[0].extra_str("account"), Some("alice"));
        assert_eq!(e.events[1].kind, "stack_resumed");

        let d: DeployList = serde_json::from_str(
            r#"{"deploys":[{"id":"a","result":"succeeded","approved_by":"alice","approved_via":"session"},
                           {"id":"b","result":"succeeded","rollback":true,"rollback_by":"198.51.100.7 · 계정 alice"},
                           {"id":"c","result":"succeeded"}]}"#,
        )
        .unwrap();
        assert_eq!(d.deploys[0].approved_via.as_deref(), Some("session"));
        assert!(d.deploys[1].rollback && !d.deploys[2].rollback && d.deploys[2].approved_by.is_none());
    }

    #[test]
    fn v010_session_role() {
        let a: SessionAccepted = serde_json::from_str(
            r#"{"status":"ok","session":"sgs_x","expires_in":600,"account":"alice","role":"deployer",
                "can":{"signer":true,"redeploy":true,"stacks":false}}"#,
        )
        .unwrap();
        assert_eq!((a.account.as_deref(), a.role.as_deref()), (Some("alice"), Some("deployer")));
        assert_eq!(a.can, Some(Can { signer: true, redeploy: true, stacks: false }));
        // 예전 서버는 역할을 주지 않는다.
        let old: SessionAccepted = serde_json::from_str(r#"{"status":"ok","session":"sgs_x","expires_in":600}"#).unwrap();
        assert!(old.can.is_none() && old.role.is_none() && old.otp_setup_required.is_none());
        // OTP 필수인 서버에서 OTP 가 없는 계정: OTP 를 켜는 세션만 받는다 (v0.12).
        let setup: SessionAccepted = serde_json::from_str(r#"{"session":"sgs_x","otp_setup_required":true}"#).unwrap();
        assert_eq!(setup.otp_setup_required, Some(true));
        let me: ManageMe = serde_json::from_str(r#"{"account":"vic","otp":false,"otp_required":true,"otp_set":false}"#).unwrap();
        assert!(me.setup_only());
        let me: ManageMe = serde_json::from_str(r#"{"account":"vic","otp":true,"otp_required":true,"otp_set":true}"#).unwrap();
        assert!(!me.setup_only());
        // 서버가 적지 않은 항목은 되는 것으로 본다.
        let part: SessionAccepted = serde_json::from_str(r#"{"can":{"stacks":false,"redeploy":null}}"#).unwrap();
        assert_eq!(part.can, Some(Can { signer: true, redeploy: true, stacks: false }));

        let list = ["alice".to_string()];
        assert!(may_approve(Some(&list), Some("alice"), Some("deployer")));
        assert!(!may_approve(Some(&list), Some("alice"), Some("viewer")));
        assert!(!may_approve(Some(&list), Some("bob"), Some("admin")));
        assert!(may_approve(None, Some("bob"), Some("admin")) && may_approve(Some(&[]), Some("bob"), Some("admin")));
        assert!(!may_approve(None, Some("bob"), Some("deployer")));
        assert!(may_approve(Some(&list), None, None));

        let pause = StackRequest { name: "shop", reason: Some("DB 점검"), ..Default::default() };
        assert_eq!(serde_json::to_string(&pause).unwrap(), r#"{"name":"shop","reason":"DB 점검"}"#);
        let ok = StackRequest { name: "shop", commit: Some("aa"), action: Some("approve"), ..Default::default() };
        assert_eq!(serde_json::to_string(&ok).unwrap(), r#"{"name":"shop","commit":"aa","action":"approve"}"#);
    }

    #[test]
    fn enroll_request_omits_otp() {
        let r = EnrollRequest { username: "u", password: "p", otp: None, public_key: "ssh-ed25519 AAAA", name: "dev-pc", approval: None };
        let text = serde_json::to_string(&r).unwrap();
        assert!(!text.contains("otp"));
        assert!(!text.contains("approval"), "새 키 등록에는 승인을 붙이지 않는다");
        let ap = serde_json::json!({"payload": "signet-approve v1\n", "signature": "sig"});
        let renew = EnrollRequest { approval: Some(&ap), ..r };
        let v: Value = serde_json::to_value(&renew).unwrap();
        assert_eq!(v["approval"]["signature"], "sig");
    }

    #[test]
    fn stack_approvals_name_what_they_cover() {
        // 서버가 같은 글자를 만들어 견준다(stacks.add_target, stacks.remove_target)
        assert_eq!(stack_add_target("blog", "octocat/blog", "main"), "blog:octocat/blog:main");
        assert_eq!(stack_remove_target("blog", "all"), "blog:all");
        let ap = serde_json::json!({"payload": "p", "signature": "s"});
        let r = StackRequest { name: "blog", cleanup: Some("containers"), approval: Some(&ap), ..Default::default() };
        let v: Value = serde_json::to_value(&r).unwrap();
        assert_eq!((v["cleanup"].as_str(), v["approval"]["signature"].as_str()), (Some("containers"), Some("s")));
        // 예전 서버에는 보내지 않는다
        assert!(!serde_json::to_string(&StackRequest { name: "blog", ..Default::default() }).unwrap().contains("cleanup"));
        let at = |v: &str| Status { server_version: Some(ServerVersion { version: Some(v.into()), ..Default::default() }), ..Default::default() }.signed_stacks();
        assert!(at("0.16.0") && at("1.0.0") && !at("0.15.13") && !at("x"));
    }

    #[test]
    fn name_check_and_replaces() {
        let c: NameCheck = serde_json::from_str(r#"{"name":"dev-pc","in_use":true,"pending":false,"same_key":false}"#).unwrap();
        assert!(c.would_replace());
        let same: NameCheck = serde_json::from_str(r#"{"name":"dev-pc","in_use":true,"pending":false,"same_key":true,"server_id":"ab12"}"#).unwrap();
        assert!(!same.would_replace());
        assert_eq!(same.server_id.as_deref(), Some("ab12"));
        let free: NameCheck = serde_json::from_str(r#"{"name":"dev-pc","in_use":false,"pending":null}"#).unwrap();
        assert!(!free.would_replace());

        let a: EnrollAccepted = serde_json::from_str(r#"{"status":"accepted","token":"sgt_x","approval":"pending","replaces":true}"#).unwrap();
        assert_eq!(a.replaces, Some(true));
        let old: EnrollAccepted = serde_json::from_str(r#"{"status":"accepted","token":"sgt_x"}"#).unwrap();
        assert!(old.replaces.is_none());

        let r = NameCheckRequest { username: "u", password: "p", name: "dev-pc", public_key: "ssh-ed25519 AAAA" };
        assert!(!serde_json::to_string(&r).unwrap().contains("otp"));
    }

    #[test]
    fn manage_shapes() {
        let me: ManageMe = serde_json::from_str(
            r#"{"account":"alice","role":"admin","otp":false,"otp_required":false,"otp_set":false,"repos":null,
                "can":{"redeploy":true,"stacks":true,"accounts":true},"remote_admin":true,"rollback":true,"server_id":"ab12"}"#,
        )
        .unwrap();
        assert!(me.is_admin() && !me.otp_set && me.repos.is_none());
        assert_eq!(me.server_id.as_deref(), Some("ab12"));
        let off: ManageMe = serde_json::from_str(r#"{"can":{"accounts":true},"remote_admin":false}"#).unwrap();
        assert!(!off.is_admin());

        let list: AccountList = serde_json::from_str(r#"{"accounts":[{"name":"bob","role":"viewer","otp":true,"repos":["o/r"],"me":false}],"max":20}"#).unwrap();
        assert_eq!(list.accounts[0].repos.as_deref(), Some(&["o/r".to_string()][..]));

        let sg: SignerList = serde_json::from_str(
            r#"{"signers":[],"pending":[{"principal":"pc2","fingerprint":"SHA256:x","requested_at":"2026-12-21T01:00:00Z","account":"bob","ip":"1.2.3.4","replaces":true}]}"#,
        )
        .unwrap();
        assert_eq!(sg.pending[0].replaces, Some(true));
        let old: SignerList = serde_json::from_str(r#"{"signers":[]}"#).unwrap();
        assert!(old.pending.is_empty());

        let st: Status = serde_json::from_str(r#"{"github":{"token":"ok","excess":["Issues"],"kind":"fine-grained","expires":null},"remote_stacks":{"enabled":true,"owners":["a","b"],"owners_added":["b"]}}"#).unwrap();
        assert_eq!(st.github.as_ref().unwrap().excess.as_deref(), Some(&["Issues".to_string()][..]));
        assert_eq!(st.remote_stacks.owners_added, vec!["b".to_string()]);
    }

    #[test]
    fn approval_payload_is_six_lines() {
        let p = approval_payload("ab12", "signer_approve", "SHA256:x", "00ff", "2026-12-21T02:10:00Z");
        assert_eq!(p, "signet-approve v1\nserver: ab12\naction: signer_approve\ntarget: SHA256:x\nnonce: 00ff\nexpires: 2026-12-21T02:10:00Z\n");
        assert_eq!(p.lines().count(), 6);
    }

    #[test]
    fn v014_history_and_merge() {
        let st: Status = serde_json::from_str(
            r#"{"stacks":[{"name":"shop","state":"rejected","github_tip":"1111111111111111111111111111111111111111",
                "history_blocked":{"commit":"1111111111111111111111111111111111111111","deployed":"2222222222222222222222222222222222222222"},
                "signature":{"status":"valid","principal":"alice","fingerprint":"SHA256:x","kind":"ssh","via":"merge",
                             "merge":{"base":"3333333333333333333333333333333333333333","head":"4444444444444444444444444444444444444444"}}},
              {"name":"blog","signature":{"status":"valid","principal":"alice","kind":"ssh"}}]}"#,
        )
        .unwrap();
        let shop = &st.stacks[0];
        let h = shop.history_blocked.as_ref().unwrap();
        assert_eq!(h.commit.as_deref(), Some("1111111111111111111111111111111111111111"));
        assert_eq!(h.accepted_by, None);
        assert!(shop.watch_error.is_none());
        assert!(shop.signature.is_merge());
        assert_eq!(shop.signature.merge.as_ref().unwrap().head.as_deref(), Some("4444444444444444444444444444444444444444"));
        // 옛 서버: 키가 없으면 전과 같다.
        let blog = &st.stacks[1];
        assert!(blog.history_blocked.is_none());
        assert!(!blog.signature.is_merge());
    }

    #[test]
    fn v0156_watch_error_and_key_name() {
        let st: Status = serde_json::from_str(
            r#"{"stacks":[{"name":"shop","in_sync":true,"state":"idle","watch_error":{"since":"2026-12-24T01:00:00Z","reason":"조회 실패: 배포 키가 거부됨"}},
                          {"name":"blog","watch_error":null}]}"#,
        )
        .unwrap();
        let w = st.stacks[0].watch_error.as_ref().unwrap();
        assert_eq!((w.since.as_deref(), w.reason.as_deref()), (Some("2026-12-24T01:00:00Z"), Some("조회 실패: 배포 키가 거부됨")));
        assert!(st.stacks[1].watch_error.is_none());
        let c: NameCheck = serde_json::from_str(r#"{"name":"pc2","in_use":false,"pending":false,"same_key":true,"key_name":"pc1","server_id":"ab"}"#).unwrap();
        assert_eq!(c.key_name.as_deref(), Some("pc1"));
        assert!(!c.would_replace());
    }

    #[test]
    fn v014_example() {
        let s: Status = serde_json::from_str(&example("status-history.json")).unwrap();
        let h = s.stacks[0].history_blocked.as_ref().unwrap();
        assert_eq!(h.commit.as_deref(), s.stacks[0].github_tip.as_deref());
        assert!(h.deployed.as_deref().is_some_and(|d| d.starts_with("9f2c1ab7")) && h.accepted_by.is_none());
        let sig = &s.stacks[1].signature;
        assert!(sig.is_merge());
        assert!(sig.merge.as_ref().and_then(|m| m.head.as_deref()).is_some_and(|h| h.starts_with("6a7b8c9d")));
    }

    #[test]
    fn history_accept_request() {
        assert_eq!(history_target("shop", "abc"), "shop:abc");
        let ap = serde_json::json!({"payload": "signet-approve v1\n", "signature": "sig"});
        let req = StackRequest { name: "shop", commit: Some("abc"), approval: Some(&ap), ..Default::default() };
        let v: serde_json::Value = serde_json::to_value(&req).unwrap();
        assert_eq!(v, serde_json::json!({"name": "shop", "commit": "abc", "approval": {"payload": "signet-approve v1\n", "signature": "sig"}}));
        // 승인을 붙이지 않는 요청에는 키가 없다.
        let plain = serde_json::to_value(StackRequest { name: "shop", ..Default::default() }).unwrap();
        assert_eq!(plain, serde_json::json!({"name": "shop"}));
    }
}

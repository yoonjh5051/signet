//! signet-client 의 공용 부분. 트레이 앱(`signet.exe`)과 중계 프로그램(`signet-sign.exe`)이 같이 쓴다.

pub mod api;
pub mod cred;
pub mod deps;
pub mod git;
pub mod http;
pub mod ipc;
pub mod paths;
pub mod pwhash;
pub mod settings;
pub mod signlog;
pub mod sshkey;
pub mod util;

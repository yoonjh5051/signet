//! signet-client 의 공용 부분. 트레이 앱(`signet`)과 중계 프로그램(`signet-sign`)이 같이 쓴다.
//! 운영체제마다 다른 부분은 각 모듈의 `sys` 에 있다.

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

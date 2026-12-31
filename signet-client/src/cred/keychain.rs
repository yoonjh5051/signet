//! macOS 키체인(로그인 키체인의 "일반 암호").
//!
//! 이 앱이 만든 항목은 이 앱만 묻지 않고 읽는다. 앱을 새로 빌드하면 서명이 달라져 macOS 가 한 번 묻는다.

// 애플이 붙인 상수의 이름(errSec…)을 그대로 견준다.
#![allow(non_upper_case_globals)]

use objc2::rc::Retained;
use objc2::runtime::AnyObject;
use objc2_core_foundation::{CFDictionary, CFRetained, CFString, CFType};
use objc2_foundation::{NSData, NSDictionary, NSMutableDictionary, NSNumber, NSString};
use objc2_security::*;

const ACCOUNT: &str = "signet";

type Dict = NSMutableDictionary<NSString, AnyObject>;

/// CFString 과 NSString 은 같은 것이다 (toll-free bridging).
fn ns(s: &CFString) -> &NSString {
    unsafe { &*(s as *const CFString).cast() }
}

fn put(d: &Dict, key: &CFString, value: &AnyObject) {
    unsafe { d.setObject_forKey(value, objc2::runtime::ProtocolObject::from_ref(ns(key))) };
}

/// 항목 하나를 가리키는 조건.
fn item(name: &str) -> Retained<Dict> {
    let d = Dict::new();
    unsafe {
        put(&d, kSecClass, ns(kSecClassGenericPassword));
        put(&d, kSecAttrService, &NSString::from_str(name));
        put(&d, kSecAttrAccount, &NSString::from_str(ACCOUNT));
    }
    d
}

fn cf(d: &Dict) -> &CFDictionary {
    unsafe { &*(d as *const Dict).cast() }
}

fn why(status: i32) -> String {
    let text = unsafe { SecCopyErrorMessageString(status, std::ptr::null_mut()) };
    text.map(|t| t.to_string()).unwrap_or_else(|| format!("오류 {status}"))
}

pub(super) fn save(name: &str, note: &str, token: &str) -> Result<(), String> {
    // 고치지 않고 지운 뒤 새로 넣는다: 예전 빌드가 만든 항목이면 그 권한 목록까지 새 앱의 것으로 바뀐다.
    delete(name).map_err(|e| format!("키체인에 있던 토큰을 지우지 못했습니다: {e} '키체인 접근' 앱에서 '{name}' 항목을 지우고 다시 등록하세요."))?;
    let d = item(name);
    let status = unsafe {
        put(&d, kSecAttrLabel, &NSString::from_str("Signet 조회 토큰"));
        put(&d, kSecAttrComment, &NSString::from_str(note));
        put(&d, kSecValueData, &NSData::with_bytes(token.as_bytes()));
        SecItemAdd(cf(&d), std::ptr::null_mut())
    };
    if status == errSecSuccess {
        Ok(())
    } else {
        Err(format!("키체인에 저장하지 못했습니다: {}", why(status)))
    }
}

/// 토큰과, 같이 적어 둔 서버 주소.
pub(super) fn load(name: &str) -> Option<(String, Option<String>)> {
    let d = item(name);
    unsafe {
        put(&d, kSecReturnData, &NSNumber::new_bool(true));
        put(&d, kSecReturnAttributes, &NSNumber::new_bool(true));
        put(&d, kSecMatchLimit, ns(kSecMatchLimitOne));
        let mut out: *const CFType = std::ptr::null();
        if SecItemCopyMatching(cf(&d), &mut out) != errSecSuccess {
            return None;
        }
        // 받은 것은 속성과 값이 든 사전이다. 버려질 때 놓아준다.
        let found = CFRetained::from_raw(std::ptr::NonNull::new(out.cast_mut())?);
        let found: &NSDictionary<NSString, AnyObject> = &*(&*found as *const CFType).cast();
        let data = found.objectForKey(ns(kSecValueData))?.downcast::<NSData>().ok()?;
        let note = found.objectForKey(ns(kSecAttrComment)).and_then(|v| v.downcast::<NSString>().ok()).map(|s| s.to_string());
        Some((String::from_utf8(data.to_vec()).ok()?, note))
    }
}

/// 없던 것이면 지운 것으로 본다.
pub(super) fn delete(name: &str) -> Result<(), String> {
    let status = unsafe { SecItemDelete(cf(&item(name))) };
    match status {
        errSecSuccess | errSecItemNotFound => Ok(()),
        // 다른 빌드가 만든 항목은 임자가 다르다며 지워 주지 않는다 (errSecInvalidOwnerEdit). 항목을 직접 가리켜 지운다.
        _ => delete_by_ref(name),
    }
}

/// `SecItemDelete` 는 항목의 임자를 보지만 이 함수는 보지 않는다. 오래된 함수이고 대신할 것이 없다.
#[allow(deprecated)]
fn delete_by_ref(name: &str) -> Result<(), String> {
    let d = item(name);
    let status = unsafe {
        put(&d, kSecReturnRef, &NSNumber::new_bool(true));
        put(&d, kSecMatchLimit, ns(kSecMatchLimitOne));
        let mut out: *const CFType = std::ptr::null();
        match SecItemCopyMatching(cf(&d), &mut out) {
            errSecSuccess => {
                let Some(found) = std::ptr::NonNull::new(out.cast_mut()) else { return Ok(()) };
                let found = CFRetained::from_raw(found);
                SecKeychainItemDelete(&*(&*found as *const CFType).cast::<SecKeychainItem>())
            }
            s => s,
        }
    };
    match status {
        errSecSuccess | errSecItemNotFound => Ok(()),
        s => Err(why(s)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 진짜 키체인에 테스트용 이름으로 넣었다 지운다.
    #[test]
    fn save_replaces_and_delete_removes() {
        let name = format!("signet:test:{}", crate::util::random_hex(8));
        assert!(delete(&name).is_ok()); // 없던 것
        if let Err(e) = save(&name, "https://a.example", "one") {
            return eprintln!("건너뜀: 쓸 수 있는 키체인이 없다: {e}");
        }
        save(&name, "https://b.example", "two").unwrap();
        assert_eq!(load(&name), Some(("two".into(), Some("https://b.example".into()))));
        delete_by_ref(&name).unwrap();
        assert_eq!(load(&name), None);
        assert!(delete_by_ref(&name).is_ok());
    }
}

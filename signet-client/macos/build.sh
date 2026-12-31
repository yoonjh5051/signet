#!/bin/sh
# macOS 앱 묶음(target/release/Signet.app)을 만든다. 어디에서 실행해도 된다.
#
#   ./macos/build.sh              만들기만 한다
#   ./macos/build.sh --install    만든 뒤 /Applications 에 넣는다 (다른 폴더면 뒤에 적는다)
#
# 서명은 기본이 임시 서명(ad hoc)이다. 이 Mac 에서 직접 빌드해 쓰기에는 충분하지만, 빌드할 때마다 서명이 달라져
# 토큰을 읽을 때 macOS 가 키체인 접근을 다시 묻는다. 코드 서명 인증서가 있으면 이름을 주면 묻지 않는다:
#
#   SIGNET_SIGN_ID="Apple Development: …" ./macos/build.sh
#
# SIGNET_UNIVERSAL=1 이면 Apple 칩과 Intel 에서 모두 도는 앱을 만든다. 나눠 줄 때 쓴다(두 번 빌드한다).
# 먼저  rustup target add aarch64-apple-darwin x86_64-apple-darwin
set -eu

install=
case "${1:-}" in
    "") ;;
    --install)
        install=${2:-/Applications}
        if [ ! -d "$install" ]; then
            echo "폴더가 없습니다: $install" >&2
            exit 2
        fi
        install=$(cd "$install" && pwd)
        ;;
    *)
        echo "쓰는 법: $0 [--install [폴더]]" >&2
        exit 2
        ;;
esac

cd "$(dirname "$0")/.."

# Homebrew 의 rustup 은 PATH 에 들어 있지 않다.
if ! command -v cargo >/dev/null 2>&1; then
    for d in "$HOME/.cargo/bin" /opt/homebrew/opt/rustup/bin /usr/local/opt/rustup/bin; do
        if [ -x "$d/cargo" ]; then
            PATH="$d:$PATH"
            export PATH
            break
        fi
    done
fi

MACOSX_DEPLOYMENT_TARGET=12.0
export MACOSX_DEPLOYMENT_TARGET
# 환경 변수나 cargo 설정이 다른 폴더를 가리켜도 아래에서 담는 곳(target/release)에 만들게 한다.
unset CARGO_BUILD_TARGET
out=target/release
if [ "${SIGNET_UNIVERSAL:-}" = 1 ]; then
    for t in aarch64-apple-darwin x86_64-apple-darwin; do
        cargo build --release --locked --bins --target-dir target --target "$t"
    done
    mkdir -p "$out"
    for b in signet signet-sign; do
        lipo -create -output "$out/$b" "target/aarch64-apple-darwin/release/$b" "target/x86_64-apple-darwin/release/$b"
    done
else
    cargo build --release --locked --bins --target-dir target
fi
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' Cargo.toml | head -n 1)

# 옆에서 다 만든 뒤에 바꿔 넣는다. 실행 중인 앱의 파일을 덮어쓰면 macOS 가 그 앱을 죽인다.
new=$out/Signet.app.new
rm -rf "$new"
mkdir -p "$new/Contents/MacOS" "$new/Contents/Resources"
cp "$out/signet" "$out/signet-sign" "$new/Contents/MacOS/"
cp assets/signet.icns "$new/Contents/Resources/signet.icns"
sed -e "s/@VERSION@/$version/g" -e "s/@MIN_MACOS@/$MACOSX_DEPLOYMENT_TARGET/g" macos/Info.plist > "$new/Contents/Info.plist"

id=${SIGNET_SIGN_ID:--}
codesign --force --options runtime --identifier local.signet.sign --sign "$id" "$new/Contents/MacOS/signet-sign"
codesign --force --options runtime --sign "$id" "$new"
codesign --verify --strict "$new"

rm -rf "$out/Signet.app"
mv "$new" "$out/Signet.app"
echo "만들었습니다: $(pwd)/$out/Signet.app"

if [ -n "$install" ]; then
    # 있던 앱 위에 그대로 복사하면 실행 파일이 제자리에서 바뀌어, 켜진 앱도 새로 켜는 앱도 macOS 가 죽인다.
    # 옆에 복사해 두고 통째로 바꾼다.
    app=$install/Signet.app
    rm -rf "$app.new"
    cp -R "$out/Signet.app" "$app.new"
    codesign --verify --strict "$app.new"
    rm -rf "$app"
    mv "$app.new" "$app"
    echo "넣었습니다: $app"
    echo "Signet 이 켜져 있으면 끝냈다가 다시 켜야 새로 만든 앱으로 바뀝니다."
fi

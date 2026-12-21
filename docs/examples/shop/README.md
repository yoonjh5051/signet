# shop — 프로젝트 틀

signet 으로 배포할 프로젝트가 갖출 모양입니다. 파일 세 개를 가져다 고쳐 쓰세요.

| 파일 | 역할 |
|---|---|
| `compose.yaml` | 서비스, 헬스체크, 프록시 네트워크 연결. 서버마다 다른 값은 `${…}`로 뺍니다 |
| `.env.example` | 서버의 `.env`에 있어야 하는 이름의 목록 |
| `signet.config.toml` | 배포 전후에 끼울 단계(마이그레이션 등). 없어도 됩니다 |

## 지킬 것

- **헬스체크를 적습니다.** signet 은 컨테이너가 `healthy`가 되는 것으로 배포의 성공을 정합니다. 프록시를 거친 접속은 확인하지 않습니다.
- **호스트 포트를 열지 않습니다.** 프록시와 같은 docker 네트워크(`${EDGE_NETWORK}`)에 붙이고, 별칭(`${COMPOSE_PROJECT_NAME}-web`)으로 부르게 합니다.
- **프록시 네트워크는 서버에서 허락해 둡니다.** `external`로 붙이는 네트워크는 서버가 허락한 것만 [정책 검사](../../../signet-server/README.md#compose-정책-검사)를 통과합니다. 서버의 스택 설정(`/etc/signet/stacks.d/shop.toml`)의 `[allow]`에 `networks = ["edge-net"]`처럼 `.env`의 `EDGE_NETWORK` 값을 적습니다. compose 안의 이름(`edge`)이 아니라 실제 네트워크 이름입니다. 적지 않으면 배포가 `정책 검사`에서 멈춥니다.
- **서버마다 다른 값은 `.env`로 뺍니다.** 서버 전용 override 파일에 의존하면 다른 서버에 올릴 때 그 파일을 다시 만들어야 합니다.
- **자료는 이름 붙은 볼륨에 둡니다.** 배포 폴더 밖의 호스트 경로를 마운트하면 서버 설정의 `[allow] binds`에 허락을 받아야 합니다.
- **`privileged`, `cap_add`, 호스트 네트워크는 피합니다.** 꼭 필요하면 서버에서 허락해야 합니다.

## 서버에서

```bash
sudo signet add-stack shop octocat/shop --url https://shop.example.com
sudoedit /srv/shop/.env             # .env.example 의 이름을 채웁니다
sudoedit /etc/signet/stacks.d/shop.toml   # [allow] networks 에 EDGE_NETWORK 값을 적습니다
sudo signet check shop
```

프록시 설정에는 이 블록을 직접 적습니다(Caddy 의 경우).

```
shop.example.com {
	reverse_proxy shop-web:8080
}
```

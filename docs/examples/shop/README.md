# shop: 프로젝트 틀

signet으로 배포할 프로젝트가 갖출 모양입니다. 파일을 가져다 이름과 포트를 고쳐 쓰세요.

| 파일 | 역할 |
|---|---|
| `compose.yaml` | 서비스, 헬스체크, 프록시 네트워크 연결 |
| `.env.example` | 서버의 `.env`에 채워야 하는 이름의 목록 |
| `signet.config.toml` | 배포 전후에 끼울 단계(마이그레이션 등). 없어도 됩니다 |

## 고쳐 쓸 때

- **헬스체크를 적습니다.** signet은 컨테이너가 `healthy`가 되는 것을 보고 배포가 성공했다고 판단합니다. 헬스체크가 없는 서비스는 떠 있기만 하면 통과합니다.
- **한 번 돌고 끝나는 서비스는** `signet.config.toml`의 `optional`에 적습니다. 적지 않으면 꺼진 컨테이너로 보고 실패합니다.
- **서버마다 다른 값은 `.env`로 뺍니다.** compose 파일에는 `${이름}`으로 적습니다.
- **호스트 포트를 여는 대신** 프록시와 같은 docker 네트워크(`${EDGE_NETWORK}`)에 붙이고, 별칭(`${COMPOSE_PROJECT_NAME}-web`)으로 부르게 합니다.
- **데이터는 이름 붙은 볼륨에 둡니다.** 배포 폴더 밖의 호스트 경로, `privileged`, `cap_add`, 호스트 네트워크는 서버에서 따로 허용해야 합니다([compose 정책 검사](../../../signet-server/README.md#compose-정책-검사)).

## 서버에서

```bash
sudo signet add-stack shop octocat/shop --url https://shop.example.com
sudoedit /srv/shop/.env                   # .env.example 의 이름을 채웁니다
sudoedit /etc/signet/stacks.d/shop.toml   # 프록시 네트워크를 허용합니다
sudo signet check shop
```

`stacks.d/shop.toml`에는 `.env`의 `EDGE_NETWORK`에 적은 실제 네트워크 이름을 적습니다. 없으면 배포가 `정책 검사`에서 멈춥니다.

```toml
[allow]
networks = ["edge-net"]
```

프록시 설정에는 이런 블록을 더합니다(Caddy의 경우).

```
shop.example.com {
	reverse_proxy shop-web:8080
}
```

# 부팅 시 Tailscale 자동 시작

부팅할 때 `/data/tailscale/tailscaled` 파일에 실행 권한이 있으면
사용자 공간 네트워킹 모드로 백그라운드에서 시작합니다. 기존
`/data/tailscale/state`의 장치 등록 정보를 재사용합니다. 다시 로그인이
필요하거나 시작에 실패하면 `/data/tailscale/tailscaled.log`에서 확인할 수
있으며, openpilot 부팅은 계속 진행됩니다.

`tailscale serve --bg`로 설정한 TCP 4561(웹 콘솔)과 6999(터미널) 전달은
저장된 상태에서 부팅 후 자동으로 복원됩니다. 전달을 처음 설정하거나
설정이 지워진 경우, 장치를 tailnet에 등록한 뒤 다음 명령을 실행하세요.

```sh
/data/tailscale/tailscale --socket=/data/tailscale/ts.sock serve --bg --tcp=4561 tcp://127.0.0.1:4561
/data/tailscale/tailscale --socket=/data/tailscale/ts.sock serve --bg --tcp=6999 tcp://127.0.0.1:6999
```

자동 시작을 해제하려면 `/data/tailscale`을 삭제하고 장치를 재부팅하세요.
이 폴더를 삭제하면 장치 등록 정보와 저장한 전달 설정도 함께 지워집니다.

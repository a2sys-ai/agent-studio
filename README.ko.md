<!-- Banner: add the Agent Studio banner image here once v0.1.0 ships. -->

<div align="center">
  <h1>Agent Studio</h1>
  <p>
    <a href="README.md">English</a> | <strong>한국어</strong>
  </p>
  <p>
    <a href="#직접-설치"><strong>직접 설치</strong></a> ·
    <a href="#문서"><strong>문서</strong></a> ·
    <a href="https://github.com/a2sys-ai/agent-studio/issues/new?template=bug_report.yml"><strong>버그 신고</strong></a> ·
    <a href="https://github.com/a2sys-ai/agent-studio/issues/new?template=feature_request.yml"><strong>기능 요청</strong></a>
  </p>
</div>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/License-Apache--2.0-blue.svg"></a>
  <a href="https://github.com/a2sys-ai/agent-studio/actions/workflows/ci.yaml"><img alt="CI" src="https://github.com/a2sys-ai/agent-studio/actions/workflows/ci.yaml/badge.svg?branch=main"></a>
  <a href="CONTRIBUTING.md#developer-certificate-of-origin-dco"><img alt="Contributions: DCO" src="https://img.shields.io/badge/contributions-DCO-green.svg"></a>
</p>

오늘날 Agent는 수 시간에 걸쳐 코드를 작성하고, 실험을 수행하며, 시스템을 운영합니다.
Agent 성능 개선은 상당한 검증 비용을 수반합니다. 하나의 변경을 신뢰하기까지 수백 회의 trial과 수천 개의 step 기록이 필요할 수 있습니다.
 
Agent Studio는 대규모 검증 작업을 편리하게 실행, 그리고 향후 버전에는 점진적으로 Agent가 개선 작업을 자체적으로 실행하도록 설계되었습니다.
임의의 commit을 벤치마크로 실행하고, 실제 개선과 반복 간 편차를 구분하며, 실패한 trial을 문제가 발생한 step부터 정확히 재실행하여, 모든 실패를 검증·수정·학습이 가능한 대상으로 전환합니다.
 
Agent Studio는 Agent의 trace에서 출발해 Agent가 구동되는 인프라까지 개선하는 루프를 설계하여, 더 많은 task를 더 빠르고 더 낮은 비용으로 완수하는 시스템을 목표로 합니다.
 
> [!NOTE]
> Agent Studio는 초기 단계에 있으며, 기능과 설정은 릴리스에 따라 변경될 수 있습니다.


<p align="center">
  <img src="docs/images/demo.gif" alt="Sample experiment에서 Add runs로 Run을 시작하고 결과와 Trace를 확인하는 화면" width="960">
</p>

## 왜 Agent Studio인가?

Agent 개선은 반복적인 과정이며, Agent Studio는 실험을 손쉽게 구성하고 실험 결과를 신뢰할 수 있도록 설계되었습니다.
하나의 Experiment에서 Agent, commit, 모델, taskset를 조합하여 테스트를 구성할 수 있고, 임의의 trial을 지정한 step까지 재현한 뒤 분기 실행할 수 있으며, 모든 모델 호출과 tool 호출은 trace로 기록됩니다.
세 요소가 결합되어 Agent 개선은 하나의 루프로 작동합니다:
 
1. **평가:** 모든 commit을 동일한 벤치마크에서 실행하여, 변경의 실제 효과와 우연에 의한 점수 변동을 구분합니다.
2. **Trace 분석:** 실패한 trial을 step 단위로 추적해 문제가 발생한 지점을 찾고, trace에서 드러난 단서를 추가 지시, 다른 tool 결과, 다른 모델과 같은 힌트로 정리합니다.
3. **최적화:** 힌트를 적용하여 해당 step부터 trial을 재실행하고, 전체 벤치마크 대신 단 한 번의 재실행으로 실패의 해결 여부를 확인한 뒤, 효과가 검증된 변경을 다음 빌드에 반영합니다.
 
루프의 각 회차는 Agent 구축에서 시작해, 다음 빌드에서 무엇을 개선해야 하는지 명확히 파악합니다.
루프는 더 나아가 Agent에 국한되지 않습니다. 하나의 task를 완수하는 데 드는 실제 시간과 비용은 Agent를 떠받치는 모델, 서빙, 인프라에 의해서도 크게 좌우되며, Agent Studio의 연구는 trace를 따라 인프라 수준까지 이어집니다.
릴리스를 거듭할수록 루프는 더욱 완결되며, 사람의 개입이 줄어들수록 Agent의 개선 속도는 빨라집니다.

## 주요 기능

- 벤치마크 실행: Admin이 벤치마크 dataset의 task로 만든 taskset으로 Agent를 실행하고 task마다 채점 결과를 받습니다.
- Agent: Agent Studio에 내장된 Agent runtime을 고르거나, `pi`, `openhands-sdk`, `acp` runtime으로 GitHub repository의 branch에서 Agent를 등록해 원하는 commit을 실행합니다.
- 채점: 각 trial을 task의 테스트로 채점하고, 테스트로 부족한 곳은 LLM judge로 채점합니다.
- Experiment: 하나의 평가 목표에 맞춰 Agent와 Run을 묶고, Run마다 점수, 비용, task별 결과를 봅니다.
- 비교: 같은 taskset으로 실행한 Run을 비교해, 변경으로 어떤 task가 고쳐지거나 깨졌는지와 그 차이가 실제인지 반복 간 편차인지 확인합니다.
- Trace 분석: trial의 모든 모델 호출과 tool 호출을 step 단위로 따라가 Agent가 어디서 왜 잘못됐는지 찾습니다.
- Fork: 끝난 trial을 고른 step부터 다른 tool 결과, 추가 지시, 다른 모델 같은 변경 하나를 적용해 이어 실행하고, 그 변경으로 문제가 해결되는지 확인합니다.
 
> [!NOTE]
> 향후 버전에서 trace 분석, Agent 실행 관리 등의 기능이 한층 강화될 예정입니다.

<table>
  <tr><th width="50%">Experiments</th><th width="50%">Run</th></tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/experiments.png" alt="Sample experiment가 있는 Experiments 목록" width="480"></td>
    <td width="50%" valign="top"><img src="docs/images/run-result.png" alt="점수, 비용, task별 상태가 보이는 Run" width="480"></td>
  </tr>
  <tr><th width="50%">Trace</th><th width="50%">Compare</th></tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/images/trace.png" alt="step과 그 안의 LLM 호출, tool 호출이 보이는 task의 Trace" width="480"></td>
    <td width="50%" valign="top"><img src="docs/images/compare.png" alt="같은 taskset으로 실행한 두 Run의 비교" width="480"></td>
  </tr>
</table>

## 직접 설치

Agent Studio는 직접 설치해 운영하며, 설치 방법은 두 가지입니다:

- [Docker Compose](deploy/compose/README.md): 한 대의 머신에서 실행해 써 봅니다.
- Kubernetes (Helm): [Helm chart](deploy/helm/agent-studio/README.md)로 kind나 k3s 클러스터에 설치합니다.

## 빠른 시작

빠른 시작은 Docker Compose 방식을 기준으로 합니다.
Git과 Docker, Docker Compose v2.24.0 이상이 필요합니다.

1. 코드를 받습니다:

   ```sh
   git clone https://github.com/a2sys-ai/agent-studio.git agent-studio
   cd agent-studio
   ```

2. 설정 파일을 만들고, 첫 Admin으로 쓸 `INITIAL_ADMIN_EMAIL`과 `INITIAL_ADMIN_PASSWORD`를 그 파일에 입력합니다.
   비밀번호는 12자 이상이어야 합니다.
   같은 파일에 [읽기 전용 GitHub token](deploy/compose/README.md#github-token)을 `GITHUB_TOKEN`으로 설정합니다. token이 없으면 GitHub이 서버에 허용하는 요청은 시간당 60회이며, 이를 다 쓰면 서버가 GitHub에서 읽는 task 정의와 branch 목록을 불러오지 못합니다.

   ```sh
   cp deploy/compose/.env.example deploy/compose/.env
   ```

3. Agent Studio를 시작합니다. 처음 시작할 때는 서버 이미지를 빌드하느라 몇 분 걸립니다.

   ```sh
   docker compose -f deploy/compose/compose.yaml up -d
   ```

4. http://localhost:8000을 열고 2단계에서 입력한 이메일과 비밀번호로 로그인합니다.
   페이지가 아직 열리지 않으면 서버가 시작하는 동안 몇 초 기다립니다.

## 첫 벤치마크 실행

Run은 Compose 설치에 포함된 단일 노드 k3s 클러스터에서 실행되며, 이 클러스터는 기본으로 꺼져 있습니다.
k3s 컨테이너는 privileged로 실행되며, 실행 전에 [Runs](deploy/compose/README.md#runs)를 참고해주세요.

1. 빠른 시작 2단계에서 만든 설정 파일인 `deploy/compose/.env`에 다음 줄을 추가합니다:

   ```sh
   STUDIO_RUNS=k3s
   ```

   그리고 다시 시작합니다. Run을 켜고 처음 시작할 때는 runner 이미지를 빌드하느라 몇 분 넘게 걸립니다.

   ```sh
   docker compose -f deploy/compose/compose.yaml up -d
   ```

2. 오른쪽 위 사용자 메뉴에서 **Settings**를 열고, **API Keys**에 모델 provider의 API key를 추가합니다.
   provider와 입력 항목은 사용자 가이드의 [API Keys](docs/guide/ko/12-user-settings.md#api-keys)에 설명되어 있습니다.
3. **Experiments**에서 **Sample experiment**를 엽니다. 서버가 첫 Admin과 함께 만든 Experiment입니다.
   **Add runs**를 누르고 Agent `sample-terminus-2`와 taskset `sample-fix-git`이 선택되어 있는지 확인한 뒤, 해당 provider의 모델을 추가하고 **Start**를 누릅니다.
   sample task의 이미지는 `linux/amd64`용으로만 배포되므로, arm64 머신에서는 Apple silicon의 Docker Desktop처럼 amd64 에뮬레이션이 필요합니다.
4. Run이 `completed`가 되면 열어서 점수와 task별 결과를 확인합니다.
   task를 열고 **Trace**를 누르면 Agent의 실행을 step 단위로 따라갈 수 있습니다.
   다른 모델 등으로 두 번째 Run을 추가하면 Experiment의 **Compare** 탭에서 두 Run을 나란히 볼 수 있습니다.


모든 설정과 업그레이드, 삭제 방법은 [deploy/compose/README.md](deploy/compose/README.md)에 있습니다.
Kubernetes에 설치하려면 [Helm chart](deploy/helm/agent-studio/README.md)를 사용합니다.

## 저장소 구조

| 폴더 | 역할 |
|---|---|
| [`backend/`](backend/README.md) | API 서버와 데이터베이스 스키마 |
| [`deploy/`](deploy/README.md) | 서버와 데이터베이스 설치: 한 대의 머신에는 [Docker Compose](deploy/compose/README.md), Kubernetes에는 [Helm chart](deploy/helm/agent-studio/README.md) |
| [`frontend/`](frontend/README.md) | 웹 화면 |
| [`harbor/`](harbor/README.md) | [Harbor](https://github.com/harbor-framework/harbor)로 벤치마크 task에서 Agent를 실행하고 각 trial을 기록하는 runner 이미지 |

## 오픈소스판

이 저장소는 Agent Studio의 오픈소스판입니다.
Apache License 2.0에 따라 무료로 쓸 수 있으며, v0.1.0부터 시작하는 자체 버전 번호를 씁니다.

## 문서

- [사용자 가이드](docs/guide/ko/) ([English](docs/guide/en/)): 첫 API key 등록부터 결과 확인까지 화면 사용법을 설명합니다. 앱의 **User guide**에서도 같은 내용을 볼 수 있습니다.
- [Configuration](docs/configuration.md): 모든 서버 설정과 각 설정의 환경 변수, Helm 값, 기본값입니다. Ollama나 LiteLLM gateway처럼 사설 네트워크의 모델 서버를 API key로 쓰려면 이 문서의 `ALLOWED_PRIVATE_LLM_HOSTS`를 참고합니다.
- [Third-party licenses](docs/third-party-licenses.md): 서버 이미지를 빌드하는 데 쓰인 모든 패키지의 라이선스입니다.
- [Contributing](CONTRIBUTING.md): 개발 환경 설정과 lint, 테스트, 로컬 실행용 `make` target입니다.

## 지원

- 버그 신고와 기능 요청은 [GitHub Issues](https://github.com/a2sys-ai/agent-studio/issues/new/choose)로 전달합니다.
- 보안 취약점은 [보안](#보안) 절에 안내된 비공개 방법으로 신고합니다.

질문은 GitHub Issues로 접수합니다. 프로젝트 초기 단계에는 응답이 늦을 수 있습니다.

## 기여

기여를 환영합니다:

- 버그와 기능 제안은 [Issues](https://github.com/a2sys-ai/agent-studio/issues)에 올립니다.
- pull request를 엽니다. 준비 방법은 [CONTRIBUTING.md](CONTRIBUTING.md)에 설명되어 있습니다.

프로젝트 초기 단계이며 Agent Studio의 추가 기능들을 지속적으로 개발 중입니다. Issue와 pull request에 대한 응답이 늦을 수 있습니다.

모든 commit에는 Developer Certificate of Origin (DCO) sign-off(`git commit -s`)가 필요합니다. CLA는 없습니다. 받아들인 pull request는 maintainer가 upstream에 반영하고, 그 변경은 향후 릴리스에 포함됩니다. 이후 원본 pull request는 종료 처리되므로, 상태가 "merged"가 아닌 "closed"로 표시됩니다.

모든 참여자는 [Code of Conduct](CODE_OF_CONDUCT.md)를 준수합니다.

## 라이선스

Apache License 2.0. [LICENSE](LICENSE)와 [NOTICE](NOTICE)에 있습니다.

이 저장소에서 "Harbor"는 Agent 평가 프레임워크인 [harbor-framework/harbor](https://github.com/harbor-framework/harbor)를 가리킵니다.
CNCF의 Harbor 컨테이너 레지스트리가 아닙니다.

## 보안

보안 취약점은 공개 이슈로 신고하지 않습니다.
[비공개 취약점 신고 양식](https://github.com/a2sys-ai/agent-studio/security/advisories/new)으로 신고합니다.
지원 버전, 응답 절차, 범위는 [SECURITY.md](SECURITY.md)에 있습니다.

---

<p align="center">Copyright © 2026 <a href="https://a2sys.ai">a2sys</a></p>

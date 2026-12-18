# API 호출

화면에서 하는 작업은 대부분 API로도 할 수 있습니다.
화면은 로그인할 때 설정되는 session cookie로 인증하지만, 스크립트는 session cookie를 얻을 수 없으므로 token을 `Authorization` header로 보냅니다.
token은 사용자 API token과 admin용 token 두 가지입니다.

아래 예시는 Studio 주소를 `STUDIO_URL`에 한 번 넣어 두고 씁니다. 값은 설치한 Studio의 주소로 바꿉니다.

```
export STUDIO_URL=http://localhost:8000
```

## 사용자 API token으로 호출하기

1. 〈Settings › User Settings › Studio API Tokens〉에서 token을 만들고 값을 복사합니다. 값은 만든 직후 한 번만 표시됩니다.
2. 요청 header에 token을 넣어 호출합니다. 요청은 token을 만든 사용자의 역할과 권한으로 처리됩니다.

```
curl -H "Authorization: Bearer $MY_TOKEN" \
     "$STUDIO_URL/api/runs"
```

- 만료되었거나 삭제한 token으로 보낸 요청은 401을 반환합니다.
- token 값을 잃어버리면 〈Settings › User Settings › Studio API Tokens〉에서 「Revoke」로 삭제하고 새로 만듭니다.

## admin용 token으로 호출하기 [Admin]

admin용 token은 배포 설정에 있는 token 하나이며, 화면에서 값을 볼 수 없습니다.
요청은 admin 권한으로 처리되고, `X-User-Email`의 계정이 실행이나 자원을 만든 사용자로 기록됩니다.

```
curl -H "Authorization: Bearer $TOKEN" \
     -H "X-User-Email: user@example.com" \
     "$STUDIO_URL/api/runs"
```

| header        | 값                                                                                                   |
| ------------- | ---------------------------------------------------------------------------------------------------- |
| Authorization | Bearer 뒤에 배포 설정의 admin용 token 값을 붙입니다. 값이 정확히 같아야 합니다                       |
| X-User-Email  | 요청한 사용자로 기록됩니다. 이미 등록된 계정이어야 하며, header 값으로 계정을 새로 만들지는 않습니다 |

- token이 틀린 경우와 email이 등록되지 않은 경우 모두 401을 반환하며, 응답으로 두 경우를 구분할 수 없습니다.
- 서버에 admin용 token이 설정되어 있지 않으면 올바른 값을 보내도 401을 반환합니다.

## token으로 할 수 없는 작업

다음 작업은 어느 token으로 요청해도 403을 반환하므로 화면에서 합니다.

- `DELETE` 요청(실행이나 Agent 삭제)
- 사용자 정보 변경(역할 등)
- Owner 변경
- 새 API token 생성
- 비밀번호 변경, 사용자 계정 추가와 비밀번호 재설정

> provider API key는 token으로도 `PUT /api/me/api-keys/{provider}`로 교체할 수 있습니다. 새 key는 provider에 확인한 뒤 저장되며, 거절되면 422를 반환하고 기존 key가 유지됩니다. 교체 전 key는 보관되지 않으므로 되돌릴 수 없습니다.

endpoint 목록은 [/docs](/docs)에 있습니다.
`/docs` 화면의 「Authorize」에 두 header를 입력하면 브라우저에서 요청을 시험할 수 있습니다.

## 실행 제출 API의 주요 필드

### 채점 모델

- ReviewBench처럼 채점 단계가 모델을 호출하는 dataset은 `verifier_model`을 생략하면 Agent Studio에 설정된 채점 모델로 채점합니다. 다른 모델은 `GET /api/studio-models`의 id로 선택하며, 사용한 채점 모델은 `GET /api/runs/{id}`의 `verifier_model`에 남습니다. 채점 모델을 쓰지 않는 dataset에 `verifier_model`을 보내면 422로 거절합니다. 설치에 채점 모델이나 채점용 key가 설정되어 있지 않으면 채점 모델을 쓰는 dataset의 제출은 503으로 거절되므로, 운영자에게 문의합니다.

### 점수 관련 응답 필드

| 필드                                       | 의미                                                                                                        |
| ------------------------------------------ | ----------------------------------------------------------------------------------------------------------- |
| resolved                                   | 통과 수                                                                                                     |
| scoring.metric                             | 실행 점수 계산 방식. `accuracy`는 통과한 trial 비율, `mean`은 reward 평균. 설정이 없는 dataset은 `accuracy` |
| `scoring.reward_min`, `scoring.reward_max` | reward 범위                                                                                                 |
| scoring.pass_threshold                     | 통과로 셀 기준. `null`인 dataset(AlgoTune)은 통과가 없어 `resolved`가 항상 0                                |
| `scoring.bar_max`, `scoring.unit`          | 막대가 꽉 차는 값, 표시 단위                                                                                |
| scoring_method                             | dataset의 채점 방식 한 줄. 값이 기록된 dataset만 있음                                                       |
| mean_scored                                | `scoring.metric`이 `mean`인 실행(ReviewBench, AlgoTune, SLDBench, AutomationBench 등)이면 `true`            |
| reward_sum                                 | `mean_scored` 실행의 점수 분자. task별 reward 합이며, 나머지 실행은 `null`                                  |

`GET /api/datasets`의 각 항목도 같은 `scoring`과 `scoring_method`를 반환합니다.

### 실행 옵션

- `POST /api/runs`의 `agent_options`는 runtime에 넘길 실행 옵션입니다. 받는 이름, 타입, 선택지, 지원 버전은 `GET /api/runtimes`의 `options`에서 확인하며, 선택한 `agent_version`이 받지 않는 옵션이나 값은 422로 거절합니다.
- 옵션 값은 실행 기록에 남으므로 secret을 넣지 않습니다.
- `POST /api/runs/batch`로 여러 Agent를 보낼 때는 `agent_options`, `harness_selection`, `agent_log_level`을 `agents`의 항목마다 적습니다. 바깥에 적으면 422로 거절합니다.
- `POST /api/runtimes/{name}/option-drops`는 선택한 모델에서 LiteLLM이 호출에서 빼는 옵션을 알려 줍니다. 경고용이며 제출을 막지 않습니다.

## Fork 요청하기

화면의 「여기서 fork」와 같은 작업을 API로 할 수 있습니다.
바꿀 수 있는 항목과 fork 할 수 없는 경우 등 상세 기능은 〈GYM › Experiments › Fork〉를 참고하세요.

| 순서 | 요청                                                  | 동작                                                                          |
| ---- | ----------------------------------------------------- | ----------------------------------------------------------------------------- |
| 1    | POST /api/runs/{id}/rollout?trial=\<trial>            | trial의 rollout을 받습니다. 처음 호출하면 등록합니다                          |
| 2    | GET /api/rollouts/{rollout_id}/steps/{part}/{step_id} | 분기할 step의 tool 호출과 결과를 읽습니다                                     |
| 3    | POST /api/rollouts/{rollout_id}/forks                 | fork를 제출합니다. 새 rollout과 1 개의 문제로 구성된 run이 생깁니다           |
| 4    | GET /api/rollouts/{rollout_id}                        | 3번 응답의 `id`를 `rollout_id`에 넣어 fork의 `status`와 `reward`를 확인합니다 |

- `trial`에는 `GET /api/runs/{id}/results`가 반환하는 `trial_name`을 넣습니다.
- 2번과 3번의 `rollout_id`는 1번이 반환한 원래 rollout의 `id`이고, 4번의 `rollout_id`는 3번이 반환한 fork의 `id`입니다. 원래 rollout의 id로 4번을 호출하면 원래 trial의 상태와 점수가 오류 없이 반환되므로 두 값을 섞지 않습니다.
- 1번은 `POST`로 호출합니다. 같은 경로의 `GET`은 이미 등록된 rollout만 찾으므로, fork 한 적 없는 trial에는 404를 반환합니다.
- step의 `part`와 `step_id`는 `GET /api/runs/{id}/trace?trial=<trial>`에서 `step`이 채워진 node로 확인합니다. `step`이 비어 있는 node는 분기 지점이 될 수 없습니다.

3번 요청 본문은 endpoint 목록(`/docs`)의 `ForkRequest`를 따릅니다.
`ROLLOUT_ID`에는 1번이 반환한 원래 rollout의 `id`를 넣어 둡니다.
`Idempotency-Key`는 제출 하나에 한 번만 만들어 변수에 담고, 다시 보낼 때 쓰도록 출력된 값을 적어 둡니다. 값이 비어 있으면 셸이 요청을 보내지 않습니다.

```
IDEMPOTENCY_KEY=$(uuidgen)
echo "$IDEMPOTENCY_KEY"

curl -X POST \
     -H "Authorization: Bearer $TOKEN" \
     -H "X-User-Email: user@example.com" \
     -H "Idempotency-Key: ${IDEMPOTENCY_KEY:?}" \
     -H "Content-Type: application/json" \
     -d '{"forked_from": {"part": 0, "step_id": 12},
          "edits": [{"type": "append_user_message",
                     "content": "수정하기 전에 실패한 테스트 출력을 읽고 원인을 확인해 줘"}]}' \
     "$STUDIO_URL/api/rollouts/$ROLLOUT_ID/forks"
```

| 필드        | 값                                                                                                                                                                                                                                                                                          |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| forked_from | 마지막으로 남길 step의 `part`와 `step_id`                                                                                                                                                                                                                                                   |
| edits       | `append_user_message`, `edit_tool_result`, `edit_tool_call` 중에서 선택합니다. 비우면 변경 없이 이어서 실행합니다. `append_user_message`는 하나만, `edit_tool_call`과 `edit_tool_result`는 함께 넣을 수 없고, 같은 `tool_call_id`를 두 번 고칠 수 없습니다. 위반 시 422 `invalid_fork_spec` |
| overrides   | `{"model": "..."}`로 모델을, `{"agent": {"kind": "...", "ref": "..."}}`로 harness 버전을 변경합니다. `kind`는 `commit`, `package`, `runner_image` 중 하나이며, harness가 지정한 버전을 받지 않으면 fork가 `failed`로 끝납니다. 생략하면 원래 모델과 버전을 씁니다                           |
| replay      | `{"strict": true}`이면 replay 결과가 기록과 다를 때 중단합니다. 생략하면 `false`. terminus-2처럼 결과를 기록과 비교할 수 없는 harness에 `true`를 보내면 422 `strict_unsupported`                                                                                                            |

- `Idempotency-Key`는 제출마다 새 값을 만듭니다. 응답을 받지 못해 다시 보낼 때는 처음 제출의 key, 계정(토큰과 `X-User-Email`), `ROLLOUT_ID`, 본문을 그대로 보냅니다. `IDEMPOTENCY_KEY=$(uuidgen)` 줄은 다시 실행하지 않고 curl만 다시 실행하며, 그 사이 다른 fork를 제출했거나 새 셸이면 적어 둔 값을 `IDEMPOTENCY_KEY`에 다시 넣은 뒤 보냅니다.이 key로 이미 만든 fork가 있으면 200과 함께 그 rollout이 반환되고 새 run은 시작되지 않습니다. 없으면 처음 제출과 같이 처리되어, fork를 만들면 201을 반환합니다. 서버가 run을 시작한 뒤 fork를 저장하지 못한 드문 경우에는 이 key로 찾을 fork가 없어 run이 한 번 더 실행될 수 있습니다. key는 계정마다 따로 기억되므로 다른 계정으로 보내면 새 fork가 만들어집니다.
- key 없이 다시 보내면 같은 fork가 run으로 한 번 더 실행됩니다. 같은 key에 다른 본문을 보내면 422를 반환합니다.
- fork의 `status`는 `queued`로 시작해 `completed`나 `failed`로 끝나며, `running`은 거치지 않을 수 있습니다. 종료를 기다릴 때는 `completed`나 `failed`가 될 때까지 확인합니다.
- fork가 끝난 뒤 status에 반영되기까지 최대 2분 정도 걸릴 수 있으므로, 1분 정도 간격으로 확인합니다.
- fork run의 id는 3번 응답부터 `labels`의 `studio.run`에 들어 있습니다.
- `reward`는 `completed` 여도 비어 있을 수 있습니다. 채점 결과 파일을 읽지 못한 경우입니다.
- `failed`로 끝난 fork는 사유가 `failure`에 있습니다. fork 기록을 읽지 못해 끝난 경우에는 `failure`가 비어 있을 수 있습니다.

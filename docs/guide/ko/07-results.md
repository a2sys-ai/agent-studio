# 결과 분석

실행 결과에서 점수와 비용을 확인하고, 실패한 문제를 골라 Agent가 어디서 잘못했는지 찾습니다.
분석은 다음 순서로 진행합니다.

1. Run 전체 결과에서 반복 간 편차와 항상 실패하는 task를 확인합니다.
2. 반복 결과에서 실패한 문제와 원인 라벨을 확인합니다.
3. 문제 상세에서 테스트 결과와 실패 원인을 확인합니다.
4. Trace에서 원인으로 보이는 step을 찾고, 〈GYM › Experiments › Fork〉로 검증합니다.

각 단계는 아래 같은 이름의 절에서 설명합니다.

Experiment의 Runs 표에서 반복을 선택하면 실행 결과가 열립니다.
위쪽 탭에서 「All · N repeats」는 Run의 모든 반복을, `#1`, `#2`는 반복 하나를 표시합니다.
완료된 반복 탭에는 점수가 함께 표시됩니다.

## Run 전체 결과

「All」 탭은 같은 Run의 반복을 모아 결과가 얼마나 안정적인지 보여 줍니다.

| 영역               | 확인할 수 있는 내용                                                                                                                                              |
| ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| KPI                | 반복 평균 성공률 ± 표준편차와 최저·최고값, 반복당 비용, token, 소요 시간                                                                                         |
| Condition          | Agent, commit, 모델, taskset 등 실행 조건. 실행 옵션은 Agent options 행에 표시되며, 선택하지 않았으면 `default`입니다                                            |
| Repeats            | 반복별 상태와 점수                                                                                                                                               |
| Problems × repeats | task별로 반복마다 통과 여부. 결과가 흔들리는 task가 위에 표시됩니다. 「Export」로 표와 Repeats 표를 Excel(.xlsx) 파일 하나로 받으며, 선택한 필터의 행만 담깁니다 |

Problems × repeats의 필터로 task를 나눠 봅니다.

| 필터              | 의미                                | 다음에 할 일                                                                                                                   |
| ----------------- | ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| 「Flaky」         | 반복에 따라 통과와 실패가 갈린 task | Agent 동작이 불안정한 지점입니다. 통과한 반복과 실패한 반복의 Trace를 〈GYM › Experiments › 결과 비교 › Compare〉로 비교합니다 |
| 「Always failed」 | 모든 반복에서 실패한 task           | Agent가 풀지 못하는 유형입니다. 〈GYM › Experiments › 결과 분석 › 문제 상세〉에서 원인을 확인합니다                            |
| 「Always solved」 | 모든 반복에서 통과한 task           |                                                                                                                                |

중지된 문제는 통과하지 않은 것으로 집계되므로, 중지된 반복이 있으면 task가 「Flaky」나 「Always failed」로 분류될 수 있습니다.
연속 점수 실행에서는 필터 대신 반복 간 reward 차이가 큰 task가 위에 표시됩니다.

## 반복 결과

반복 탭에서는 실행 하나의 결과를 확인합니다.
실행 중에는 값이 계속 갱신됩니다.

| 영역                                | 확인할 수 있는 내용                                                                                                                                                                                                                |
| ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| KPI                                 | 점수, 비용, token, 소요 시간                                                                                                                                                                                                       |
| Problem status                      | 문제별 결과를 칸 하나씩 표시합니다. 초록은 `resolved`, 빨강은 `failed`, 회색은 `stopped`, 파랑은 `running`, 점선 칸은 대기(`queued`) 또는 실행 안 됨(`not run`)입니다. 칸에 마우스를 올리면 task 이름과 상태가 표시됩니다          |
| Why failed                          | 실패한 문제의 원인 라벨별 건수입니다. 노란 막대는 Agent 밖(provider, 환경, harness)의 원인입니다. 막대를 선택하면 문제 목록이 선택한 원인으로 필터링됩니다                                                                         |
| Problems                            | task별 상태와 결과입니다. task와 원인으로 검색합니다                                                                                                                                                                               |
| 「Raw log · harness · infra layer」 | 실행 로그입니다. 접힌 상태로 열리며, 실패한 실행에서는 펼쳐진 상태로 열립니다. 실행 중에는 최근 로그만, 실행이 끝나면 전체 로그가 표시됩니다. 실행이 시작되지 않았으면 「러너 pod이 아직 시작하지 못했습니다」와 사유가 표시됩니다 |

| 문제 상태 | 의미                                                                                                                                        |
| --------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| resolved  | 채점 완료, 만점                                                                                                                             |
| failed    | 점수가 만점 미만                                                                                                                            |
| stopped   | 채점 전에 종료되어 점수 없음. 풀지 못한 것이 아니라 끝내지 못한 것이므로 `failed`와 구분합니다. 실행 중 중지된 trial도 stopped로 표시됩니다 |
| running   | 실행 중                                                                                                                                     |

- 점수의 분모는 채점된 task 수가 아니라 제출한 task 수입니다. 6개 task 중 3개만 채점되었다면 3/6으로 계산합니다. 반면 Problem status 머리의 「N / M resolved」는 채점된 문제만 세므로, 채점되지 않은 문제가 있으면 점수와 다르게 보입니다.
- 모든 문제의 채점이 끝나도 「채점이 끝나 산출물을 수집하고 있습니다.」가 표시되는 동안에는 반복이 `running`으로 남아 있습니다. 산출물 수집이 끝나면 최종 상태가 반영됩니다.

### 연속 점수 task의 반복 결과

ReviewBench, AlgoTune, SLDBench처럼 task마다 연속값 reward를 내는 dataset은 Success rate 대신 Score로 표시합니다.
점수는 reward 합을 제출한 task 수로 나눈 평균입니다.

- 값은 dataset 단위로 표시합니다. 0\~1 범위는 100을 곱한 값(ReviewBench `45.8`), 상한이 없는 속도 배수는 `1.92×`(AlgoTune), -1\~1 범위는 원래 값(SLDBench `0.16`)입니다.
- Score 옆 ⓘ 에 채점 방식, 집계 방식, 범위가 있습니다.
- 상태 칸과 막대 색은 범위 안 위치로 정합니다. 범위의 70% 이상은 초록, 30% 이하는 빨강, 나머지는 노랑입니다.
- 실패 원인을 분류하지 않아 Why failed, 문제 목록의 Reward와 Cause 열이 없습니다. reward가 낮은 이유는 Trace에서 찾습니다.

### 여러 모델로 실행한 Run

라우터처럼 호출마다 다른 모델이 처리하는 실행에는 처리 모델별 값이 추가로 표시됩니다.
처리 모델이 2개 이상 기록된 실행에만 표시되며, 현재 terminus-2와 mini-swe-agent 실행만 처리 모델을 기록합니다.

- KPI 아래 Models 표에 모델별 호출 수, 비율, 입력, 캐시 입력, 출력, 비용이 표시됩니다. 비율 기준은 호출 수와 총 token 중에서 선택합니다.
- 문제 목록에 Models 열이 추가되고, 문제 목록 위의 「모든 문제」, 「한 모델만」, 「여러 모델」로 문제를 필터링합니다.
- `모델 미기록`은 처리 모델을 알 수 없는 호출이며 비용에 포함되지 않습니다.

### 실패 원인

원인 라벨은 실행 산출물의 사실을 기준으로 규칙이 정합니다.
규칙에 해당하지 않는 실패는 `원인 미분류`로 표시됩니다.
원인에 마우스를 올리면 기록된 예외가 표시됩니다.

| 원인 라벨         | 조건                                                                  | 조치                               |
| ----------------- | --------------------------------------------------------------------- | ---------------------------------- |
| wrong fix         | 예외 없이 종료했으나 테스트 실패                                      | Agent 수정                         |
| budget exhausted  | 제한 시간을 모두 사용                                                 | Agent 또는 Timeout multiplier 확인 |
| provider error    | 모델 provider가 요청을 거절                                           | key와 모델 설정 확인               |
| memory exhausted  | Agent나 Agent가 실행한 명령이 메모리를 모두 사용해 강제 종료          | Agent의 메모리 사용 축소           |
| disk exhausted    | 디스크 한도 초과로 종료                                               | Agent의 디스크 사용 축소           |
| environment error | 이미지 빌드 실패, 노드 자원 부족, cluster 연결 끊김 등 실행 환경 오류 | Agent와 무관하므로 다시 실행       |
| harness error     | 위 여섯에 해당하지 않는 예외                                          | Trial의 예외 메시지 확인           |

## 문제 상세

문제 목록에서 task를 선택하면 trial 하나의 기록이 열립니다.
위쪽에 Reward, Duration, Cost, Tokens, Turns가 표시됩니다.
Reward 아래에는 통과한 테스트 수(tests N / M passed)가 표시되고, Duration, Cost, Turns에는 같은 반복의 중앙값이 함께 표시됩니다.
「Prev」, 「Next」로 같은 반복의 이전·다음 task로 이동합니다.

| 탭       | 확인할 수 있는 내용                                                                                                                                                               |
| -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Overview | Timeline과 trial이 끝난 방식 한 문장, Problem(Agent가 받은 문제 지문 `instruction.md`), Trial(trial 이름, taskset, Agent, model, provider, 시작 시각, 예외), trial에서 만든 Forks |
| Trace    | Agent의 모델 호출과 tool 호출 기록. 〈GYM › Experiments › 결과 분석 › Trace 읽기〉 참고                                                                                           |
| Files    | trial 산출물. 테스트 결과는 `verifier/` 아래 파일에서 확인합니다                                                                                                                  |

Timeline의 막대를 선택하면 Trace 탭에서 선택한 구간의 span이 열립니다.
실행 중인 trial은 Trace가 10초마다 갱신됩니다.

## Trace 읽기

Trace는 Agent의 호출(span)을 순서대로 기록합니다.
왼쪽은 span 목록, 오른쪽은 선택한 span의 내용입니다.
trial에서 만든 Fork가 있으면 「나란히」로 원래 trial과 Fork의 Trace를 나란히 비교하고, 「현재 문제만」으로 trial 하나의 Trace를 봅니다.
맨 위 Timeline 머리에 시간, span 수, token, cache, 비용 합계가 있고, 펼치면 모든 span을 하나의 시간축에서 확인이 가능합니다.

| 종류   | 내용                                                                         |
| ------ | ---------------------------------------------------------------------------- |
| turn   | prompt 하나를 처리하는 구간                                                  |
| system | 모델에 보낸 시스템 프롬프트                                                  |
| user   | 과제 지시, 또는 Fork가 추가한 메시지                                         |
| step   | turn 안의 반복 한 번. llm과 tool을 묶습니다. 이전 실행에는 없을 수 있습니다  |
| llm    | 모델 호출. 입력, 응답, token, 비용. Tools sent는 모델에 보낸 tool 이름입니다 |
| tool   | tool 호출. 인자와 결과                                                       |

| 표시             | 의미                                                                                          |
| ---------------- | --------------------------------------------------------------------------------------------- |
| 빨간 행, 빨간 점 | 실패한 호출                                                                                   |
| 빨간 ↻           | 같은 인자로 다시 호출한 tool. Agent가 같은 동작을 반복하는 지점이며, 성공한 호출에도 붙습니다 |
| 주황 행          | 출력 한도로 잘린 llm 응답. 응답이 속한 turn 이름도 주황으로 표시됩니다                        |

span을 찾고 읽는 방법은 다음과 같습니다.

- 목록 위의 「All」, 「llm」, 「tool」, 「failed」로 span 종류를 거르고, 「Collapse all」, 「Expand all」로 목록을 접거나 펼칩니다.
- 목록 위의 「Tree」와 「Metrics」로 보기를 전환합니다. 「Metrics」는 step(또는 turn)별 Duration, Model time, Input, Cache, Output, Cost를 표로 비교하며, 열 머리글로 정렬하고 ↑↓ 키로 이동합니다. 시간이나 비용이 몰린 step을 찾을 때 사용합니다. subagent를 호출한 줄에는 `subagent 2`처럼 수가 붙고, 비용 기록이 없는 호출이 있으면 Total 비용 앞에 ≥ 가 붙습니다.
- turn이나 step을 선택하면 「Time breakdown」에서 모델 호출과 tool 시간을 나누어 표시합니다.
- 내용 위의 ↑, ↓ 버튼으로 이전·다음 span으로 이동합니다. 구획 머리를 선택하면 접히며, 접은 상태는 다른 span을 선택해도 유지됩니다. output만 펼쳐 두고 span을 옮겨 가며 결과만 읽을 때 사용합니다.
- tool span의 tool_call_id와 llm 응답의 tool_calls id는 서로의 span으로 이동하는 링크입니다.
- 내용이 매우 긴 span은 앞뒤만 표시되며, 「전체 받기」로 원문을 불러옵니다. 그보다 큰 내용은 「Download problem data」로 받습니다.
- 처리 모델이 2개 이상인 trial은 모델 선택 상자로 한 모델의 호출만 강조해 봅니다.
- token과 비용은 llm에만 기록되므로 turn, step에서 중복 집계되지 않습니다.

원인으로 보이는 step을 찾았다면 〈GYM › Experiments › Fork〉로 조건을 바꿔 검증합니다.

### Trace 다운로드 (`trajectory.json`)

「Download run data」와 「Download problem data」(〈GYM › Experiments › 결과 분석 › 실행 관리〉)는 trial의 파일을 ZIP으로 받습니다. Agent의 harness가 기록하는 경우, 각 trial 폴더에는 `agent/trajectory.json`이 들어 있습니다.
ATIF 형식으로 된 trial의 전체 기록으로, Agent가 수행한 모든 step이 시간순으로 메시지, 모델의 추론, tool 호출과 결과, token과 함께 담깁니다.
Trace 화면이 보여 주는 기록과 같으며, 이 파일로 Agent Studio 밖에서도 Agent의 행동을 평가할 수 있습니다. 예를 들어 스크립트로 여러 trial을 비교하거나 다른 모델에게 검토를 맡길 수 있습니다.

| 키 | 내용 |
| --- | --- |
| `schema_version` | 파일의 ATIF 버전 |
| `session_id` | 실행 세션 ID |
| `agent.name`, `agent.version`, `agent.model_name` | Agent 이름, 버전, 사용 모델 |
| `steps[]` | 시간순 step 목록. `source`는 `system`(시스템 프롬프트), `user`(과제 지시), `agent`(Agent 행동) 중 하나입니다 |
| `steps[].message` | 시스템 프롬프트, 과제 지시, 또는 Agent가 밝힌 분석과 계획 |
| `steps[].timestamp` | step이 끝난 시각(ISO 8601, UTC) |
| `steps[].model_name` | step에서 호출한 모델 |
| `steps[].reasoning_content` | 모델 내부 추론. 기록된 경우에만 있습니다 |
| `steps[].tool_calls[]` | 요청한 tool 호출: `tool_call_id`, `function_name`, `arguments` |
| `steps[].observation.results[]` | tool 실행 결과: `source_call_id`(대응하는 `tool_call_id`), `content`(출력 원문, 응답 형식 오류일 때는 오류 메시지) |
| `steps[].metrics` | step의 token 수: `prompt_tokens`, `completion_tokens`, `cached_tokens` |
| `final_metrics` | 실행 전체 합계: `total_prompt_tokens`, `total_completion_tokens`, `total_cached_tokens` |

tool 이름, tool 인자의 하위 키, `extra` 아래의 값은 Agent마다 다르므로 여기서 설명하지 않습니다.

## 실행 관리

| 위치                                    | 작업                                                                                                                                                                |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 「Stop」                                | 실행 중인 테스트를 중지합니다. 실행 중인 반복의 탭에서는 그 반복만, 「All」 탭이나 이미 끝난 반복의 탭에서는 Run의 실행 중인 반복을 모두 중지하며 기록은 유지됩니다 |
| More actions(⋯) › 「Download run data」 | 실행 전체를 ZIP으로 받습니다. 문제 상세의 「Download problem data」는 문제 하나를 받습니다                                                                          |
| More actions(⋯) › 「Delete」            | 「All」 탭에서는 Run을, 반복 탭에서는 「Delete #N」으로 그 반복만 삭제합니다. 실행 기록이 삭제되며 되돌릴 수 없습니다. storage의 산출물은 유지됩니다                |
| 제목 아래 태그 줄의 「Edit」            | 태그를 수정합니다. 태그가 없으면 「+ Tag」가 표시됩니다. 「Save」로 저장하고 「Cancel」로 취소합니다                                                                |

ZIP의 구성은 다음과 같습니다.

- 루트에 `manifest.json`(실행 이름, Agent, commit, 모델, dataset, 시작 시각)이 있고, trial마다 디렉터리 하나에 산출물과 `spans.json`이 들어 있습니다.
- 「All」 탭에서 받으면 반복마다 `repeat-1/`, `repeat-2/` 디렉터리가 생깁니다. 반복을 합친 trial이 50개를 넘으면 「All」 탭에서는 받을 수 없고 반복 탭에서 하나씩 받습니다. 반복 하나의 trial이 50개를 넘으면 문제 상세의 「Download problem data」로 문제를 하나씩 받습니다.
- 텍스트가 아닌 파일과 읽지 못한 파일은 ZIP에 담지 않고 경로를 `manifest.json`에 기록합니다.
- 받지 못하면 request id가 표시됩니다. 문의할 때 함께 전달합니다.

다시 실행하는 방법은 〈GYM › Experiments › 실행 › 다시 실행〉을 참고합니다.

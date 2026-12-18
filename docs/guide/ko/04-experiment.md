# Experiments

Experiment는 Agent를 복합적인 설정으로 다수의 평가를 한번에 수행, 실행 기록 데이터를 수집, 다른 Agent 설정으로 테스트를 재현하여 다양한 실험을 실행하는 공간입니다.
예를 들어 "prompt 변경이 Terminal-Bench 성공률을 높이는지" 를 확인하려면 Experiment를 생성하고, 비교할 Agent 버전을 같은 taskset으로 실험을 실행하여 비교할 수 있습니다.

![Experiments](../en/images/experiments.png)

| 단계       | 목적                                                                                                   | 문서                               |
| ---------- | ------------------------------------------------------------------------------------------------------ | ---------------------------------- |
| Agent 등록 | 평가 대상 코드(repository, branch)와 runtime을 정해 실행마다 같은 Agent를 사용합니다                   | 〈GYM › Experiments › Agent 등록〉 |
| 실행       | Agent 버전, 모델, taskset 조건별 성공률을 측정합니다. 같은 조건을 반복 실행해, 실제 차이와 반복 실행의 편차를 구분합니다 | 〈GYM › Experiments › 실행〉       |
| 결과 분석  | 실패한 문제와 원인을 찾아 다음 수정 대상을 정합니다                                                    | 〈GYM › Experiments › 결과 분석〉  |
| Fork       | 원인으로 보이는 step에서 조건만 바꿔 다시 실행해 원인 추정이 맞는지 확인합니다                         | 〈GYM › Experiments › Fork〉       |
| 결과 비교  | 조건 간 차이가 반복 편차보다 큰지 판정해 변경을 채택할지 결정합니다                                    | 〈GYM › Experiments › 결과 비교〉  |

## Experiment 찾기

Experiments 목록에서 「All」은 모든 Experiment를, 「Mine」은 사용자가 Owner 이거나 실행을 제출한 Experiment를 표시합니다.
Taskset으로 필터링하고, 검색 항목에서 이름, Owner, 설명을 찾습니다.
행을 선택하면 Experiment가 열립니다.

| 열       | 내용                                                                                     |
| -------- | ---------------------------------------------------------------------------------------- |
| Owner    | Owner입니다. `+2`처럼 붙은 숫자는 Owner 외에 실행을 제출한 사용자 수입니다               |
| Models   | 실행에 사용한 모델입니다. 처음 2개가 표시되며, `+2`처럼 붙은 숫자는 나머지 모델 수입니다 |
| Runs     | 총 테스트 Run 수, 테스트를 실행 한 Agent 수, 반복 수, 테스트 실패 횟수 입니다            |
| Best     | 가장 많이 사용한 taskset에서 Run 평균이 가장 높은 값입니다                               |
| Cost     | 테스트 비용의 총 합입니다                                                                |
| Activity | 실행 중이면 running, queued 수와 진행률, 아니면 마지막으로 시작한 시각입니다             |

Experiment, Runs, Best, Cost, Activity 열 머리글을 선택하면 선택한 열로 정렬합니다.
기본 정렬은 실행 중인 Experiment 우선, 그다음 최근 순입니다.

## Experiment 생성

![New Experiment](../en/images/new-experiment.png)

1. Experiments에서 「New Experiment」를 선택합니다.
2. 항목을 입력하고 「Create」를 선택합니다. 생성한 Experiment가 열립니다.
3. Agent를 등록하고 실행을 제출합니다. 〈GYM › Experiments › Agent 등록〉, 〈GYM › Experiments › 실행〉 참고.

| 항목            | 내용                                          | 제한                                                                   |
| --------------- | --------------------------------------------- | ---------------------------------------------------------------------- |
| 「Name」        | Experiment 이름입니다                         | 필수, 200자 이하. 대소문자를 구분하지 않고 다른 Experiment와 중복 불가 |
| 「Description」 | 평가 목적입니다. 목록과 Overview에 표시됩니다 | 선택. 2000자 이하                                                      |

Experiment 오른쪽 위의 「Settings」에서 이름과 설명을 변경합니다.

설치할 때 지정한 첫 Admin 계정에는 Sample experiment가 미리 만들어져 있습니다.
repository가 필요 없는 `sample-terminus-2` Agent와 Terminal-Bench 2.0 task 1개로 구성된 `sample-fix-git` taskset이 들어 있어, 〈Settings › User Settings › API Keys〉에서 API key를 등록하면 Agent를 등록하지 않고 바로 「Add runs」로 실행해 볼 수 있습니다.

## 진행 상황 확인

![Experiment](../en/images/experiment.png)

Experiment 상단에 Owner, Run 수와 반복 수, 진행 상태가 표시됩니다.
Owner 외에 실행을 제출한 사용자가 있으면 Owner 옆에 `외 N명`으로 표기됩니다.
탭은 Overview, 〈GYM › Experiments › 결과 비교 › Compare〉, 〈GYM › Experiments › 결과 비교 › History〉, 〈GYM › Experiments › 공유〉입니다.

Overview 탭에서 Agent별 성적과 실행 상황을 확인합니다.

| 영역              | 확인할 수 있는 내용                                                                                                                                                                                                                                                           |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 「Best by agent」 | 선택한 taskset에서 Agent별 최고 Run의 반복 평균 순위입니다. 흐린 띠는 ± 표준편차이며, Agent를 선택하면 해당 Agent의 최고 Run이 열립니다. 상위 10개와 사용자의 Agent가 표시되며, 「모두 보기」로 전체를 펼칩니다. 선택한 taskset에 완료된 Run이 없는 Agent는 표시되지 않습니다 |
| 「Running now」   | 실행 중인 반복과 완료된 문제 수입니다. 행을 선택하면 실행 결과가 열립니다. 대기 중인 반복은 따로 모아 표시합니다                                                                                                                                                              |
| Agents            | 등록된 Agent의 runtime, Source(`repo@branch`), 최근 실행한 버전 3개, 반복 수, Run 수, 실패한 반복 수입니다. 이름을 선택하면 〈GYM › Experiments › Agent 등록 › Agent 상세〉가 열립니다                                                                                        |
| Runs              | 반복 목록입니다. 최근 시작 순이며, 행을 선택하면 〈GYM › Experiments › 결과 분석〉이 열립니다                                                                                                                                                                                 |

Runs 표에서 반복을 찾고 묶는 방법은 다음과 같습니다.

- 검색 항목에서 Agent, commit, 실행자, 태그를 찾습니다.
- Status, Agent, Model, Taskset, Tag로 필터링합니다. Agent, Model, Taskset 필터는 선택할 값이 2개 이상일 때, Tag 필터는 태그가 있는 실행이 있을 때 표시됩니다. 「Clear filters」로 모든 필터를 해제합니다.
- 「Group by condition」을 선택하면 같은 Run의 반복을 한 줄로 묶어 반복 수, 상태 비율, 완료된 반복의 평균 성공률 ± 표준편차, 반복당 평균 비용을 표시합니다.
- 「Hide failed」는 `failed`, `stopped` 반복을 숨깁니다. 묶어 볼 때는 표시되지 않습니다.
- Run 이름 뒤의 `#2 / 3`은 Run의 반복 3개 중 두 번째라는 뜻입니다.

| 상태      | 의미                                                                                                    |
| --------- | ------------------------------------------------------------------------------------------------------- |
| queued    | 실행 대기입니다. Experiment 화면은 30초마다 상태를 갱신합니다                                           |
| running   | 실행 중입니다                                                                                           |
| completed | 실행 완료입니다. 점수가 0이어도 완료입니다                                                              |
| failed    | 실행 중 오류로 채점하지 못했습니다                                                                      |
| stopped   | 사용자가 중지했거나, API key 예산이나 사용자 예산이 소진되었거나 key가 만료되어 자동으로 중단되었습니다 |

## 알림

직접 제출한 Run이 끝나거나 멈추면 화면 상단 종 버튼에 알림이 발생합니다.
종 버튼을 열면 모두 읽음으로 바뀌며, 항목을 선택하면 알림의 실행으로 이동합니다.
실행이 자동으로 중단되면 알림에 사유가 표시됩니다.
key 예산이 소진되었거나 key가 만료된 경우 key를 교체하거나 예산을 늘린 뒤 다시 실행하고, 사용자 예산이 소진된 경우 관리자에게 증액을 요청합니다.

## 공유

Access 탭에서 공개 범위와 Editors를 설정합니다.

![Access](../en/images/access.png)

| 공개 범위 | 조회                                                                      | 실행 추가, 설정 변경 |
| --------- | ------------------------------------------------------------------------- | -------------------- |
| Public    | 로그인한 모든 사용자                                                      | Owner와 Editors      |
| Private   | Owner와 Editors. 다른 사용자에게는 목록, 비교, 통계에도 표시되지 않습니다 | Owner와 Editors      |

- Editors는 다른 사용자가 추가한 실행도 삭제할 수 있습니다.
- 삭제, 공개 범위, Editors 변경은 Owner만 할 수 있으며, Admin은 Owner 권한을 모두 가집니다.
- Viewer는 Editors에 추가할 수 없습니다. 먼저 역할을 Member 이상으로 변경해야 합니다. Editors는 50명까지 추가할 수 있습니다.
- Owner나 Editors가 아닌 사용자에게는 Experiment 위쪽에 Owner에게 Editor 등록을 요청하라는 안내와 「Access 보기」가 표시됩니다.

## 삭제

「Delete」를 선택하면 삭제될 Run, 반복, Fork, Agent 연결, 리포트 수와 남는 Agent 수가 표시됩니다.
확인하면 Experiment와 Run, Agent 연결, 리포트가 함께 삭제되며 되돌릴 수 없습니다.

- 다른 Experiment에서 사용하지 않는 Agent는 함께 삭제되고, 다른 Experiment가 사용하는 Agent는 유지됩니다.
- storage에 산출물은 유지됩니다.
- 완료되지 않은 반복이 있으면 확인 창에 「완료되지 않은 실행이 있습니다. 실행을 먼저 중지하세요.」가 표시되고 「Delete」가 비활성화됩니다. 실행을 중지하거나 끝난 뒤 다시 삭제합니다.

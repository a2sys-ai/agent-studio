# 결과 비교

같은 taskset으로 실행한 결과를 비교해 변경이 실제로 개선인지 판정합니다.
Run 끼리 비교하려면 Compare 탭을, Agent 하나의 commit별 점수 변화를 보려면 History 탭을 사용합니다.

## Compare

Compare 탭은 taskset 하나의 Run을 Summary 표에 놓고, 선택한 Run을 Baseline과 비교합니다.

1. 위쪽에서 taskset을 선택합니다. 처음에는 최신 Run 6개가 선택됩니다.
2. 기준으로 삼을 Run의 ⋯ 에서 「Set as baseline」을 선택합니다. 기본 Baseline은 맨 위 Run입니다.
3. Success 열의 판정을 확인합니다.

Baseline과의 성공률 차이에 95% 구간을 계산해 판정합니다.

| 판정      | 의미                                                               |
| --------- | ------------------------------------------------------------------ |
| Better    | 구간 전체가 Baseline보다 높음                                      |
| Worse     | 구간 전체가 Baseline보다 낮음                                      |
| Uncertain | 구간이 0을 포함함. 같다는 뜻은 아니며, 반복을 늘려 다시 확인합니다 |

반복이 5회 미만이거나, 반복마다 task 목록이나 task별 시도 수가 다르거나, 한쪽 Run의 반복 성공률이 모두 같으면 구간을 계산하지 않고 차이만 표시합니다. 어느 한쪽에서 모든 trial이 채점 전 오류로 끝난 task는 비교에서 빠지며, 두 Run에 공통으로 남는 task가 없으면 차이도 표시하지 않습니다.
판정이 필요한 Run은 「Repeats」를 5 이상으로 실행합니다.

판정을 선택하면 계산 과정이 표시됩니다.
Run 이름 아래에는 Baseline과 다른 실행 조건(Model, Agent, Harness, Agent options, Config)이 표시됩니다.
한 조건만 다르면 조건 이름이, 두 가지 이상 다르면 `Differs · ` 뒤에 조건 이름들이 표시됩니다.
Differs는 결과 차이를 한 조건의 영향으로 보기 어렵다는 뜻입니다.
Match는 판정하는 조건이 모두 같다는 뜻이고, Not recorded는 기록되지 않은 조건이 있어 같은지 알 수 없다는 뜻입니다.

- 한 번에 6개까지 비교하며, 6개를 선택하면 나머지 행은 선택할 수 없습니다. 선택하지 않은 행에도 값이 표시되지만 「비교에 넣지 않음」이 붙고 판정은 없습니다.
- 반복이 모두 실패하거나 중지된 Run은 표에서 제외되며, 제외된 수가 Summary 제목 옆에 표시됩니다.
- 완료된 반복만 집계합니다. 새로 완료된 반복은 「Refresh」로 반영합니다.
- 「Refresh」 옆의 「Export」로 비교한 Run의 Summary 표를 Baseline과의 차이와 함께 Excel(.xlsx) 파일 하나로 받습니다.
- 행 끝 ⋯ 의 「Edit runs」로 Run의 일부 반복을 제외합니다.
- 표 아래 「Add group」으로 같은 taskset을 실행한 다른 Experiment의 Run을 추가합니다. 추가한 Run은 현재 Experiment로 복사되지 않습니다.

| 하단 탭           | 확인할 수 있는 내용                                                                               |
| ----------------- | ------------------------------------------------------------------------------------------------- |
| By task           | task별 결과. 결과가 갈린 task의 trial 2개를 선택해 「Compare traces」로 Trace를 나란히 비교합니다 |
| Stability         | 같은 Run의 반복 간 성공률 편차                                                                    |
| Model × Agent ref | 모델과 Agent 버전 조합별 성공률                                                                   |
| Conditions        | Baseline 대비 실행 조건 비교. 값이 다른 행은 색으로 표시됩니다                                    |

### 리포트 저장

「Save report」는 현재 비교 구성(선택한 Run, 제외한 반복, Baseline, task 필터)과 제목, 질문, Notes를 저장합니다.
리포트는 저장한 Experiment의 「Saved reports」에서 엽니다.

- 결과를 저장하지 않고 열 때마다 저장된 Run으로 다시 계산합니다. Run이 삭제된 그룹은 deleted로 표시됩니다.
- 리포트를 연 상태에서 「Save report」를 선택하면 「Edit report」가 열리고 Baseline을 변경할 수 있습니다. 「Update report」는 현재 비교 구성으로 리포트를 덮어씁니다.
- 리포트를 연 상태에서 Taskset을 변경하면 리포트가 닫힙니다.

## History

![History](../en/images/history.png)

History 탭은 Agent 하나의 점수가 commit에 따라 어떻게 변했는지 보여 줍니다.
개선이 누적되는지, 특정 commit에서 성능이 떨어졌는지 확인할 때 사용합니다.

1. 위쪽에서 Agent, Taskset, Model을 선택합니다. Taskset은 Agent의 Run이 있는 것만, Model은 선택한 taskset에서 2개 이상 사용했을 때만 표시됩니다. Agent 상세의 「History」로 열면 Agent가 선택되어 있습니다.
2. 차트에서 「Runs」는 반복마다 점을, 「Commit avg」는 commit과 모델별 평균을 표시합니다. 「Commit order」는 commit을 같은 간격으로, 「Date」는 시작 시각 기준으로 배치합니다.
3. 점에 마우스를 올려 값을 확인하고, 「Runs」에서 점을 선택하면 선택한 반복의 실행 결과가 열립니다. 모델이 다섯 개를 넘으면 넘는 모델은 선이 그려지지 않습니다.
4. 차트 아래 Commits 표에서 commit별 평균 ± 표준편차와 반복 수를 확인하고, 행을 펼쳐 반복 목록을 엽니다.

- 채점된 문제가 하나 이상인 완료된 반복만 표시합니다. Fork 실행은 commit 평균에 포함되지 않습니다.
- 선택한 task 일부만 실행하고 끝난 반복도 평균에 포함됩니다. 점수가 크게 떨어진 commit은 행을 펼쳐 채점 수를 함께 확인합니다.
- repository 없이 실행되는 Agent는 commit이 기록되지 않아 표시되지 않으며, Agent 목록에 `(커밋 축 없음)`으로 표시됩니다.

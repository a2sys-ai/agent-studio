# 시작하기

- Member 또는 Admin 계정으로 로그인하고 모델 제공업체에서 발급받은 API key를 준비합니다.
- Taskset 생성에는 Admin 권한이 필요합니다. 공개된 Taskset 을 사용한다면 03편부터 진행할 수 있습니다.

## 로그인 및 API key 등록

[![영상: 로그인 및 API key 등록](../en/images/video-sign-in-api-keys.png)](https://www.youtube.com/watch?v=mnO2LuFq9F8)

- 설치 환경에 따라 회원 가입과 이메일, Google 또는 GitHub 로그인을 지원합니다.
- API Keys 에서는 기본 Provider 와 사용자 지정 Provider 의 API key 를 등록할 수 있습니다.
- Verify and save 는 Provider 를 통해 API key 의 유효성을 확인한 후 저장합니다.

## Taskset 생성 및 공개

[![영상: Taskset 생성 및 공개](../en/images/video-create-taskset.png)](https://www.youtube.com/watch?v=-GWBkOnYVr4)

- Datasets 에서 평가 목적에 맞는 Dataset 을 찾고 필요한 Task 를 검색할 수 있습니다.
- Taskset 은 선택한 Task 를 하나로 묶어 여러 Run 에서 재사용할 수 있게 합니다.
- Admin 은 Taskset 을 공개하기 전에 Selected 탭에서 선택한 Task 를 검토할 수 있습니다.

## Experiment 생성 및 Agent 추가

[![영상: Experiment 생성 및 Agent 추가](../en/images/video-experiments-and-agents.png)](https://www.youtube.com/watch?v=rFOreo8x28c)

- Experiment 에서 관련 Agent, Run, 평가 결과를 한곳에서 관리할 수 있습니다.
- 새 Agent 는 내장 Runtime 또는 GitHub repository 의 코드를 사용할 수 있습니다.
- 하나의 Agent 를 여러 Experiment 에 연결할 수 있으며, 연결된 모든 Experiment 에서 Agent 이름과 설명을 공유합니다.

## 첫 벤치마크 실행

[![영상: 첫 벤치마크 실행](../en/images/video-first-benchmark-run.png)](https://www.youtube.com/watch?v=TdLlGjTnohM)

- Add runs 에서 벤치마크에 사용할 Agent 버전, Model, Taskset 을 선택할 수 있습니다.
- Repeats 와 Concurrent trials 는 반복 횟수와 동시 실행 수를 정합니다. Timeout multiplier 와 Tags 도 설정할 수 있습니다.
- Run 상세 화면에는 진행 상태, 전체 Score, Task 별 Reward 가 표시됩니다.

## Run 복제 및 모델 변경

[![영상: Run 복제 및 모델 변경](../en/images/video-duplicate-and-change-model.png)](https://www.youtube.com/watch?v=_7yL2xyxr9M)

- Duplicate 는 원본 결과를 유지한 채 Run 설정을 복사합니다.
- 복제한 Run 에서는 Provider, Agent 버전, Taskset 을 유지하고 Model 만 변경할 수 있습니다.
- 두 Run 의 Score 를 통해 동일한 조건에서 Model 별 성능을 비교할 수 있습니다.

## Run 반복 실행 및 결과 차이 확인

[![영상: Run 반복 실행 및 결과 차이 확인](../en/images/video-repeat-and-inspect-variation.png)](https://www.youtube.com/watch?v=5hbc-oJghoI)

- Add repeat 는 동일한 Agent 와 Model 로 같은 Task 를 다시 실행합니다.
- Repeats 표에는 회차별 성공률이, Success rate 에는 전체 성공률이 표시됩니다.
- Flaky 필터는 실행 회차에 따라 성공과 실패가 엇갈린 Task 를 보여 줍니다.

## 모델별 성공률, 비용 및 task 결과 비교

[![영상: 모델별 성공률, 비용 및 task 결과 비교](../en/images/video-compare-models.png)](https://www.youtube.com/watch?v=ZS9bnej4y9c)

- Summary 에서는 Model 별 성공률, 반복 횟수, Task 당 평균 비용을 비교할 수 있습니다.
- Conditions 는 Run 간에 값이 다른 설정을 강조해 표시합니다.
- By task 에서는 각 Task 에 대한 Model 별 성공 횟수와 시도 횟수를 확인할 수 있습니다.

## Trace 와 Files 에서 실패 원인 찾기

[![영상: Trace 와 Files 에서 실패 원인 찾기](../en/images/video-diagnose-with-trace-and-files.png)](https://www.youtube.com/watch?v=mBIMXcQ-H5g)

- Overview 에는 해당 Trial 의 Reward 와 통과한 테스트 수가 표시됩니다.
- Trace 에서는 Model 호출과 도구의 입력값 및 실행 결과를 순서대로 확인할 수 있습니다.
- Files 의 검증 로그에는 예상값과 실제 결과가 다른 항목이 표시됩니다.

## Fork 로 지시문 추가 후 원본과 결과 비교

[![영상: Fork 로 지시문 추가 후 원본과 결과 비교](../en/images/video-fork-and-compare.png)](https://www.youtube.com/watch?v=7r1J42NLrZ0)

- Fork here 는 원본 Trial 을 유지하면서 선택한 단계에서 Fork 를 생성합니다.
- Add message 에서 분기 이후 Agent 가 따를 지시문을 추가할 수 있습니다.
- Side by side 에서는 원본 Trial 과 Fork 의 실행 과정, 결과, Reward 를 나란히 비교할 수 있습니다.
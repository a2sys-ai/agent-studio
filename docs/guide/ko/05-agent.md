# Agent 등록

Experiments를 실행하려면 Agent를 등록합니다.
Agent는 GitHub repository의 branch 이거나 Agent Studio에 내장된 runtime이며, 실행할 때마다 commit이나 버전을 선택합니다.
등록한 Agent는 등록한 Experiment에 연결되고, 다른 Experiment에도 연결해 함께 사용할 수 있습니다.

1. Experiment 화면 우측 상단에서 「Add agent」를 선택합니다.
2. 새로 등록하려면 「New agent」를, 다른 Experiment에 등록된 Agent를 사용하려면 「Choose existing」을 선택합니다.
3. 항목을 입력하거나 Agent를 선택한 뒤 「Add agent」를 선택합니다.

## 새 Agent 등록

![Add agent](../en/images/add-agent.png)

「New agent」에서 입력하는 항목입니다.
입력 중에 규칙을 검사하며, 규칙에 맞지 않는 항목이 있으면 항목 아래에 사유가 표시되고 「Add agent」가 비활성화됩니다.

| 항목        | 내용                                                                                                                                                                                                                                                                                                                      | 제한                                                                                                                                               |
| ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| Name        | Experiment 화면에서 Agent를 구분하는 이름입니다. 입력하는 동안 규칙과 중복을 검사합니다                                                                                                                                                                                                                                   | 필수. 소문자, 숫자, `-`만 사용하며 50자 이하. `-`로 시작하거나 끝날 수 없습니다. 모든 Agent를 통틀어 중복 불가                                     |
| Runtime     | Agent를 실행할 방식을 선택합니다. 선택한 runtime에 따라 아래 GitHub repo, Branch, Package Dir, Entry file의 표시 여부가 정해집니다. 기본값은 terminus-2입니다. 목록은 두 묶음으로 나뉘며, Your repository 아래 runtime은 GitHub repository의 Agent를 실행하고 Built into Harbor 아래 runtime은 repository가 필요 없습니다 | 필수                                                                                                                                               |
| GitHub repo | Agent 코드가 있는 repository입니다. `owner/repo` 형식으로 입력하면 branch 목록을 불러옵니다. repository를 요구하는 runtime에서만 표시됩니다                                                                                                                                                                               | 필수. GitHub URL을 붙여 넣어도 됩니다. 조회할 수 없으면 항목 아래에 「Repository를 찾을 수 없습니다. 이름과 접근 권한을 확인하세요.」가 표시됩니다 |
| Branch      | 실행할 코드의 branch입니다. repository를 입력한 뒤 목록에서 선택합니다. repository를 요구하는 runtime에서만 표시됩니다                                                                                                                                                                                                    | 필수. 등록 후 변경 불가                                                                                                                            |
| Package Dir | repository 안에서 Agent 패키지가 있는 경로입니다. 비우면 repository 루트를 사용합니다. 수정하면 이후 제출하는 실행부터 새 경로를 사용합니다. repository를 요구하는 runtime에서만 표시됩니다                                                                                                                               | 선택. 200자 이하. `/`로 시작하거나 `..` 폴더를 포함할 수 없습니다                                                                                  |
| Entry file  | Package Dir 기준으로 실행할 파일입니다. 비우면 `main.py`를 실행하며, repository에 `[project.scripts]`가 선언되어 있으면 선언된 스크립트를 우선 사용합니다. 진입 파일을 받는 runtime에서만 표시됩니다                                                                                                                      | 선택. 200자 이하                                                                                                                                   |
| Labels      | Agent 상세에 표시할 값입니다. 입력하고 Enter로 추가합니다                                                                                                                                                                                                                                                                 | 선택. 20개까지, 각 50자 이하. 같은 값은 한 번만 추가됩니다                                                                                         |
| Description | Agent에 대한 설명입니다                                                                                                                                                                                                                                                                                                   | 선택. 2000자 이하                                                                                                                                  |

- 설정이 같은 Agent도 이름을 다르게 등록하면 복수 등록이 가능합니다.
- 다른 Experiment에서 사용된 Agent를 「Choose existing」에서 선택이 가능합니다. 동일한 Agent를 재등록하면 실행 기록이 두 개의 별도 Agent로 나뉘어 〈GYM › Experiments › 결과 비교 › History〉에서 이어서 볼 수 없습니다.

## 기존 Agent 연결

「Choose existing」에는 모든 Experiment의 Agent가 이름순으로 표시됩니다.
검색 항목에서 이름, 등록자, runtime, repository, branch로 찾습니다.

1. 연결할 Agent를 선택합니다. 다수의 Agent를 선택할 수 있습니다.
2. 「Add N agents」를 선택합니다. Experiment 화면 위에 연결한 Agent 수와 이름이 표시됩니다.

| 표시                       | 의미                                                                                 |
| -------------------------- | ------------------------------------------------------------------------------------ |
| Experiment N곳에서 사용 중 | 현재 Experiment에 연결되지 않은 Agent이며, Agent를 사용하는 다른 Experiment 수입니다 |
| 이미 등록됨                | 현재 Experiment에 이미 연결되어 선택할 수 없습니다                                   |
| 「Archived」, 「Restore」  | 현재 Experiment에서 Archive 된 연결입니다. 「Restore」로 복원합니다                  |

- 연결할 수 없는 Agent와 사유가 표시됩니다.
- 등록 시 다른 사용자가 연결하거나 삭제한 Agent가 있으면 목록을 다시 불러와 변경된 행이 갱신됩니다.
- Experiment에서 수정한 이름과 설명은 연결된 다른 Experiment에도 반영됩니다.

## ACP Agent 등록

runtime 「ACP agent」는 Agent Client Protocol(ACP)로 동작하는 Agent를 실행합니다. Agent 상세, 실행 화면, API에는 이 runtime이 `acp`로 표시됩니다.
repository는 uv Python 프로젝트이며, Entry file이 표준 입출력으로 Agent를 시작합니다. 자세한 형식은 Agent Studio 소스의 `docs/acp-agent-repo.md`에 있습니다.
실행 시 Agent는 모델을 `AGENT_MODEL`로, 그 모델에 등록한 키를 `AGENT_API_KEY`로 받습니다. `AGENT_BASE_URL`은 키의 주소 뒤에 `/v1`을 붙인 값이며, Anthropic 공식 주소의 키에는 주어지지 않으므로 아래 Agent에는 다른 키를 사용합니다.

ACP 모드가 이미 있는 Agent는 `main.py`에서 이 변수를 옮겨 담고 그 모드를 시작하는 작은 repository로 실행합니다. 아래 두 Agent는 Agent Studio 소스의 `harbor/agents/acp_repo_samples/`에 있으며, 폴더를 repository에 복사해 사용합니다.

| Agent            | 예제 폴더          | 설명                                                                                                                                                                                                     |
| ---------------- | ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| OpenHands CLI    | `openhands`        | `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL`(`openai/` 뒤에 `AGENT_MODEL`)을 설정하고, 저장된 Agent 설정이 없으면 기본 설정을 저장한 뒤 `openhands acp --override-with-envs --always-approve`를 실행합니다 |
| DeepSeek harness | `deepseek-harness` | `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`을 설정하고, 작업 컨테이너에는 shell 명령을 가둘 sandbox가 없으므로 `DSH_PERMISSION_MODE=danger-full-access`를 설정한 뒤 포함된 `dsh --profile acp`를 시작합니다  |

- DeepSeek harness는 `AGENT_BASE_URL/messages`의 Anthropic Messages API를 호출하므로, 그 API를 제공하는 주소로 키를 등록합니다. 키를 등록할 때 그 주소의 `/v1/models`에서 모델 목록도 확인합니다.
- 두 Agent 모두 ACP로 token 사용량을 보내지 않아 실행의 token과 비용이 비어 있습니다.

## Agent 찾기

Overview 탭의 Agents 표는 Agent가 10개를 넘으면 검색 항목과 정렬이 표시됩니다.
이름, 등록자, repository, branch의 일부를 입력하면 일치하는 Agent만 남으며, 대소문자는 구분하지 않습니다.
정렬은 등록순, 이름순, 반복 많은 순에서 선택합니다.

## Agent 상세

Agents 표에서 Agent 이름을 선택하면 Agent 상세가 열립니다.

| 영역                | 확인할 수 있는 내용                                                                                                 |
| ------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Description         | 등록할 때 입력한 설명                                                                                               |
| Runs                | 현재 Experiment에서 Agent로 실행한 최근 반복 5건. 행을 선택하면 〈GYM › Experiments › 결과 분석〉이 열립니다        |
| 「Version History」 | repository를 요구하는 runtime이면 commit 목록입니다. 나머지 runtime은 실행을 제출할 때 버전을 정합니다              |
| Meta                | runtime, repository, branch, package_dir, entry_file, 등록자, 등록일                                                |
| Experiments         | Agent를 사용하는 Experiment와 각 실행 수, Archive 여부. 이름을 선택하면 선택한 Experiment의 Agent 상세로 이동합니다 |

- 「History」: Agent를 선택한 상태로 〈GYM › Experiments › 결과 비교 › History〉 탭을 엽니다.
- 「Add runs」: Agent가 선택된 상태로 〈GYM › Experiments › 실행〉 창을 엽니다.
- 「Edit」: Agent 정보를 수정합니다. 〈GYM › Experiments › Agent 등록 › Agent 수정〉 참고.
- 「Remove」: 현재 Experiment에서 제거하거나 Archive 합니다. 〈GYM › Experiments › Agent 등록 › Agent 제거〉 참고.

## Agent 수정

Agent 상세의 「Edit」에서 Name, Package Dir, Entry File, Labels, Description을 수정합니다.
각 항목의 제한은 〈GYM › Experiments › Agent 등록 › 새 Agent 등록〉과 같습니다.

- repository와 branch는 「Locked」로 표시되며 변경할 수 없습니다. 변경이 필요하면 새 Agent를 등록합니다.
- 다른 Experiment에도 연결된 Agent이면 위쪽에 연결된 Experiment 이름이 표시되며, 저장한 값은 연결된 Experiment에도 반영됩니다.
- Archive 된 Agent는 수정할 수 없습니다.

## Agent 제거

Agent 상세의 「Remove」는 현재 Experiment와의 연결에만 적용되며, 결과는 현재 Experiment에 Agent의 실행 기록이 있는지에 따라 달라집니다.

| 상황             | 결과                                                                                                                                                                                                                                                      |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 실행 기록이 없음 | 확인 창에서 「Remove」를 선택하면 현재 Experiment에서 제거됩니다. 다른 Experiment에도 연결되지 않은 Agent는 삭제되며, 이름을 다시 사용할 수 있습니다                                                                                                      |
| 실행 기록이 있음 | 삭제 대신 Archive 되며 확인 창의 버튼은 「Archive」입니다. 실행 기록은 유지되고, Agents 표에 「Archived」로 남습니다. 현재 Experiment에서는 Archive 된 Agent로 새 Run을 추가할 수 없으며, 다른 Experiment에서는 계속 사용합니다. 「Restore」로 복원합니다 |

실행 기록까지 삭제하려면 Archive 확인 창에서 「Delete with runs」를 선택한 뒤 「Delete N runs」를 선택합니다.
이미 Archive 된 Agent에서 「Remove」를 선택하면 바로 이 삭제 확인 창이 열립니다.
현재 Experiment의 실행 기록이 삭제되며 되돌릴 수 없습니다.
다른 Experiment의 실행 기록과 storage의 산출물은 유지됩니다.
「Delete N runs」를 선택했을 때 완료되지 않은 실행이 있으면 확인 창에 「완료되지 않은 실행이 있습니다. 실행을 먼저 중지하세요.」가 표시되고 삭제되지 않습니다.

# Datasets

벤치마크 dataset과 task를 조회하고, task를 선택해 taskset으로 구성합니다.
공개된 taskset은 〈GYM › Experiments › 실행〉 화면에서 선택할 수 있으며, 처음 실행에 사용된 후에는 이름과 task가 고정됩니다.

> 목록에는 공개 Harbor registry와 Harbor Hub의 dataset, 그리고 설치할 때 지정한 dataset repository의 dataset이 표시됩니다. dataset의 task를 실행하려면 Admin이 해당 task로 taskset을 만듭니다.

![Datasets](../en/images/datasets.png)

## Datasets 목록

Admin은 「All registry (N)」에서 registry의 전체 dataset과 공개 여부를 관리합니다.

## Dataset 상세

![Dataset 상세](../en/images/dataset.png)

| 탭               | 내용                                                              |
| ---------------- | ----------------------------------------------------------------- |
| 「About」        | 설명, 권장 용도, 버전, 출처                                       |
| 「Tasks (N)」    | task 목록. task를 선택하면 지시문과 task별 실행 결과가 표시됩니다 |
| 「Tasksets (N)」 | taskset별 task 수, 상태, 실행 수, 사용 중인 Experiment            |
| 「Usage」        | dataset을 사용한 Experiment와 Run                                 |
| 「Manage」       | 공개 설정 (Admin)                                                 |

상단 버튼은 역할에 따라 다릅니다. Admin에게는 「Publish」(또는 「Unpublish」), 「Edit details」, 「New taskset」이 표시되고, 다른 사용자에게는 「Use in New Experiment」가 표시됩니다. 「Use in New Experiment」는 dataset의 공개된 taskset 목록을 보여 주며, 하나를 선택하면 해당 taskset이 입력된 「New Experiment」가 열립니다. 공개된 taskset이 없으면 비활성화됩니다.

## Taskset 생성 (Admin)

「New taskset」에서 이름과 설명을 입력하고, 「All tasks」에서 task를 선택해 저장합니다.
「Select all N」은 표시된 100행을 넘어 검색된 task를 모두 선택합니다.

| 항목            | 내용                                                                                                                  | 제한                                                                                  |
| --------------- | --------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| 「Name」        | taskset 이름입니다. 실행 화면의 Taskset 목록과 결과 비교에 표시됩니다                                                 | 필수. 영문, 숫자, `_`, `.`, `-`만 사용하며 200자 이하. 실행에 사용된 후에는 변경 불가 |
| 「Description」 | taskset의 구성 기준이나 용도입니다                                                                                    | 선택. 2000자 이하                                                                     |
| Tasks           | 「All tasks」에서 포함할 task를 선택합니다. 검색으로 좁힌 뒤 「Select all N」로 검색된 task를 모두 선택할 수 있습니다 | 1개 이상. 실행에 사용된 후에는 변경 불가                                              |

## Taskset 관리 (Admin)

- 실행에 사용되지 않은 taskset은 이름, 설명, task를 모두 변경할 수 있습니다. 실행에 사용된 taskset은 설명과 공개 여부만 변경할 수 있습니다.
- task 구성을 변경하려면 「Duplicate」로 복제하여 수정합니다.
- 「Published」를 선택하면 숨기고, 「Hidden」을 선택하면 공개합니다. 숨긴 taskset은 실행 화면에 표시되지 않습니다. 다만 Admin에게는 Experiment가 마지막에 사용했거나 실행 결과의 「Duplicate」로 연 「Add runs」의 taskset이 숨겨도 표시됩니다.
- Archive 된 taskset은 Unarchive 한 후 공개할 수 있습니다.

## Dataset 공개 (Admin)

「Manage」 탭에서 설정합니다.

| 항목                 | 내용                                                                                                                                               |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| 「Publish」          | 공개 여부. 공개하면 모든 사용자에게 표시됩니다                                                                                                     |
| 「Details」          | 표시 제목, 설명, 권장 용도. 제목을 비우면 registry 이름이 표시됩니다                                                                               |
| 「Version & source」 | 출처, 공개 버전, 최신 버전, 네트워크 설정. 「Select version」으로 공개 버전을 변경하고 「Refresh from registry」로 registry 정보를 다시 불러옵니다 |

# DreamAX Nodes for Griptape

[English](README.md) · 한국어

버전: **1.0.0**. 라이선스: [MIT](LICENSE).

DreamAX 이미지·비디오 생성을 위한 Griptape 노드 두 개를 제공합니다.
노드 개발 기준은 [공식 Griptape 노드 개발 가이드](https://github.com/griptape-ai/griptape-nodes-node-development-guide/blob/main/node-development-guide-v3.md)입니다.

## DreamAX 노드 구성 예시

![Griptape의 DreamAX 노드 구성 예시](docs/images/dreamax-node-workflow.png)

## 주요 기능

- 이미지 노드 1개, 비디오 노드 1개에서 모델을 이름으로 검색·선택
- 모델 스키마에 따른 해상도·화면비·길이·FPS 등 생성 옵션 구성
- 생성 개수 1~5개의 독립 작업을 병렬 제출하며 모델별 개수 필드는 작업당 1로 전달
- 모델별 레퍼런스 개수·미디어 유형·역할 검증, 텍스트 전용 모델의 레퍼런스 거부
- 모델·프로젝트 목록 자동 조회와 선택 항목 옆 Refresh 버튼
- Project 그룹에서 프로젝트·보드·본인 담당 태스크를 이름으로 선택
- 이미지·비디오 전용 Preview와 기본 파일 저장 설정
- 비동기 작업 조회, 성공·실패 분기, 인증된 결과 다운로드

## 설치

개발 검증 기준은 Python 3.12와 Griptape Nodes Engine 0.101.0입니다.
패키지는 Python 3.12~3.13을 지원하며 등록 설정의 엔진 버전은 0.101.0입니다.
이후 엔진 버전은 별도 호환성 검증이 필요합니다.

### 라이브러리 등록

1. [dreamax-ai/griptape-dreamax](https://github.com/dreamax-ai/griptape-dreamax) 저장소를 복제하거나 다운로드합니다.
2. Griptape Nodes Settings → Libraries to Register에
   `griptape-nodes-library.json`의 절대 경로를 등록합니다.
3. 엔진을 재시작하거나 재로드하고 DreamAX 라이브러리에서 노드를 추가합니다.

```text
git clone https://github.com/dreamax-ai/griptape-dreamax.git
```

소스 ZIP은 압축을 풀고 해당 폴더의 `griptape-nodes-library.json`을 등록하세요.
wheel만 설치하면 노드 라이브러리가 등록되지는 않습니다.

실행 의존성은 등록 JSON에 선언되어 있으며 엔진이 설치를 처리합니다.

### 개발 환경

```powershell
cd path/to/griptape-dreamax
uv sync --locked
```

고정된 개발용 엔진과 테스트 도구를 설치합니다. 이 명령만으로 라이브러리가 등록되지는 않습니다.

## 인증

Settings → API Keys & Secrets에 `DREAMAX_API_KEY`를 정확한 철자로 등록하세요.
엔진 프로세스의 `DREAMAX_API_KEY` 환경변수가 SecretsManager보다 우선합니다.

노드 API 서버는 `https://dreamax.ai`로 고정되어 있습니다.
API 키는 노드 파라미터에 저장하지 않으며 Git에 커밋하면 안 됩니다.
`.env.example`에서 필요한 환경변수 형식을 확인할 수 있습니다. 라이브러리는 `.env`를 자동으로 읽지 않으므로 엔진 프로세스 환경변수 또는 SecretsManager에 키를 설정하세요.

## 시작하기

1. DreamAX Image Generation 또는 DreamAX Video Generation을 추가합니다.
2. 모델을 이름으로 선택합니다. 키가 있으면 목록을 자동 조회합니다.
3. 필요하면 Project·Board·Task를 선택합니다. 본인 담당 태스크만 표시됩니다.
4. 프롬프트를 작성하고 그룹 없이 표시되는 모델별 생성 옵션을 설정합니다.
5. Input Images에서 항목을 추가하고 항목의 입력 포트에 이미지 출력을 연결합니다. 비디오 모델은 조건에 따라 Input Videos 또는 Input Media로 표시됩니다. 역할 선택지가 있으면 역할을 선택합니다.
6. `output_file`을 설정하고 실행한 뒤 Preview에서 결과를 확인합니다.
7. 단일 결과는 `image`/`video`, 전체 결과는 `images`/`videos`를 연결해 사용합니다.

Project 변경 시 하위 목록과 모델을 조회하고, Board 변경 시 프로젝트 하위 목록을 갱신합니다.
조회 실패 후 재시도하거나 서버 변경사항을 반영하려면 Model 또는 Project 옆 Refresh 버튼을 누르세요.

## 파라미터

### 기본 화면

| 파라미터 | 설명 |
| --- | --- |
| `model` | 이름으로 표시하며 API에는 해당 모델 ID를 전달합니다. |
| `generation_count` | Generation Count 드롭다운 1~5. 모델의 요청당 최대 개수와 별개인 독립 작업 수이며 기본값은 1입니다. |
| `prompt` | 여러 줄 입력. 최대 40,000자이며 모델 제한이 추가 적용됩니다. |
| 모델별 생성 옵션 | 그룹 없이 표시되는 `input_schema` 기반 옵션. 이름·기본값·선택지·제한은 모델마다 다릅니다. |
| Input Images (`references`) | 펼칠 수 있는 입력 목록. 항목 포트의 유형과 최대 개수는 모델 스키마를 따릅니다. 비디오 전용·혼합 모델은 Input Videos/Input Media로 표시되며, `input_count=0` 모델은 연결을 금지합니다. |
| `reference_role` | 선택적 역할. 역할이 없거나 레퍼런스를 지원하지 않으면 숨깁니다. |
| Project / Board / Task | Project 그룹 안의 선택적 목적지 설정입니다. |
| `timeout` | 생성·결과 다운로드 대기 제한(초). 기본 1,800, 범위 1~86,400입니다. |
| Preview | Griptape 전용 이미지·비디오 파라미터로 첫 결과를 표시합니다. |
| `output_file` | ProjectFileParameter 기반 저장 위치와 FileOutputSettings 설정입니다. |

선택적 width/height 스키마 필드는 해상도·화면비 설정으로 대체하여 노출하지 않습니다.
모델이 명시적으로 필수로 지정한 가로·세로 값은 유지합니다.

### 기본 숨김 항목

| 파라미터 | 설명 |
| --- | --- |
| `model_schema` | 선택된 모델의 입력·레퍼런스 스키마입니다. |
| `model_parameters` | API `params` 직접 지정. 모델별 개수 필드는 작업당 1로 정규화합니다. |
| `idempotency_key` | 중복 제출을 방지하기 위한 선택적 키입니다. |
| `resume_job_id` | 새 생성 없이 기존 작업을 조회합니다. |
| `resume_job_ids` | 중복 없는 작업 ID를 최대 5개 조회합니다. 단일 재개 입력과 동시에 지정할 수 없습니다. |
| `generation_ids` / `generation_jobs` | 요청 순서의 작업 ID와 작업별 상태·제출 키·오류·저장 미디어입니다. |
| `provider_response` | 비밀정보를 제외한 제공자 응답입니다. |
| `idempotency_key_used` | 이번 실행에서 사용한 제출 키입니다. |
| `media_urls` | Artifact 출력과 중복되는 결과 URL 목록입니다. |

기존 워크플로·프로그램 연동을 위해 삭제하지 않고 숨긴 항목입니다.
별도의 고급 설정 표시 스위치나 작업 복구 버튼은 제공하지 않습니다.

### 출력

이미지 노드는 `image`, `images`; 비디오 노드는 `video`, `videos`를 제공합니다.
공통 출력은 `generation_id`, `generation_status`, 진단 항목,
기본 상태 출력 `was_successful`/`result_details`입니다.
실행 흐름은 Succeeded 또는 Failed로 분기합니다.

## 레퍼런스와 결과 저장

미디어 ID가 포함된 DreamAX Artifact는 `references/from-media`로 등록합니다.
그 외 지원되는 Artifact는 `presign → PUT → confirm` 순서로 업로드합니다.
기존 `reference_id`/`media_id` 객체도 지원합니다.
지원하지 않는 개수·역할·미디어 유형은 작업 제출 전에 거부합니다.

작업은 job ID로 조회합니다. 결과에 media ID가 있으면 인증된 다운로드 API를 호출하고,
ProjectFileParameter로 저장한 뒤 엔진 다운로드 URL을 반환합니다.
이미지는 PNG로 다운로드하며, 비디오는 MP4·MOV·WebM을 지원합니다.
서명된 저장소 URL에는 API 키를 전달하지 않습니다.

미디어 ID가 없는 기존 형식의 결과는 로컬 저장 대신 반환된 URL을 유지합니다.

## 문제 해결과 제한

- 키 없음: 엔진 환경변수 또는 SecretsManager에 `DREAMAX_API_KEY`를 등록하세요.
- 모델·옵션 없음: Model을 새로고침하세요. 옵션은 서버의 현재 카탈로그에 따라 달라집니다.
- Task 목록 없음: 현재 사용자 membership에 배정된 태스크만 표시됩니다.
- 레퍼런스 오류: 선택한 모델의 입력·레퍼런스 스키마를 확인하세요.
- 시간 초과: 기본 대기는 30분입니다. 레퍼런스 준비·업로드는 이 타이머 시작 전에 수행됩니다.
  클라이언트 대기 종료는 서버 작업 취소를 의미하지 않습니다.
- 완료 후 미디어 미준비: 최대 20분 추가 조회하지만 생성 timeout 제한이 먼저 적용됩니다.
- 복구: 프로그램 연동으로 `generation_id`를 `resume_job_id`에 지정하면 새 제출 없이 조회합니다.
  제출 결과가 불확실하면 `idempotency_key_used`를 `idempotency_key`에 재사용하세요.
- GET은 일시 오류 시 재시도하며, 과금 가능한 POST 제출은 자동 재시도하지 않습니다.

모델별 기능·동시 실행 제한·쿼터·보관 기간은 DreamAX에서 결정합니다.
README에 고정 모델 비교표나 검증되지 않은 쿼터 값을 기재하지 않습니다.

## 병렬 생성과 복구

Generation Count만큼 작업을 병렬 제출하며 레퍼런스는 한 번만 준비합니다.
모델별 개수 필드는 작업당 1로 전달합니다. 서버 실제 동시 처리량은 DreamAX 큐·계정
제한에 따르며 선택 개수가 늘어나면 과금도 증가합니다.

결과 목록은 완료 순서가 아닌 요청 순서로 정렬하고 첫 성공 결과를 Preview로 표시합니다.
병렬 저장 파일에는 자동 번호를 붙이며 FileOutputSettings의 고정 파일명도 구분합니다.
일부 실패나 timeout에서도 성공 결과와 알려진 ID는 보존합니다. 성공 결과가 하나라도
있으면 partial/Succeeded, 없으면 Failed로 처리합니다. 로컬 취소는 서버 작업을 취소하지 않습니다.

복구할 미완료 ID만 숨김 입력 `resume_job_ids`에 지정하면 생성용 모델·프롬프트·레퍼런스
없이 조회합니다. 새 제출이나 업로드는 하지 않습니다. 제출 응답이 유실되면
submission_unknown과 제출 키를 남기며 자동 재제출하지 않습니다. 배치 키를 재사용할 때는
동일 개수·설정을 유지해야 합니다. 완료된 ID까지 재개하면 결과를 다시 다운로드합니다.

## 문서와 라이선스

- [공식 노드 개발 가이드](https://github.com/griptape-ai/griptape-nodes-node-development-guide)

개발 가이드는 기술 참고 자료입니다. DreamAX가 작성한 연동 코드와 포함된 예제는
[MIT 라이선스](LICENSE)로 제공합니다. 저작권·라이선스 고지를 유지하는 조건으로
상업적 이용을 포함한 사용·수정·재배포가 가능합니다.

### API 이용 조건 및 지원 범위

- 이 라이선스는 DreamAX API 이용 권한이나 무료 생성 Credit을 제공하지 않습니다. API 이용에는 DreamAX 계정·API Key 및 적절한 권한이 필요하며, 해당 계약·서비스 이용약관·Credit 과금 정책이 별도로 적용됩니다.
- 본 패키지는 기본 연동 레퍼런스이며, 전체 API를 구현한 SDK나 모든 모델·Griptape 버전과의 호환성을 보장하는 제품은 아닙니다. 사용 가능한 기능은 DreamAX API와 실행 환경에 따라 달라집니다.
- 지원 범위는 제공된 기본 연동 구현을 기준으로 합니다. 고객별 수정본·추가 기능·호환성 대응은 기본 지원에 자동 포함되지 않으며 별도 협의가 필요합니다.
- Griptape 및 외부 의존성에는 각자의 라이선스가 적용되며, 본 패키지의 MIT 라이선스로 변경되지 않습니다. 소프트웨어는 라이선스에 명시된 대로 보증 없이 제공됩니다.

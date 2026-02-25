# Sway 미디어 스크래퍼

공개 Microsoft Sway 링크에서 이미지/영상 파일을 자동으로 다운로드하고, 내보내기 허용 시 Word 파일(`.docx`)도 저장하는 Python CLI입니다.

영문 문서는 [README_en.md](README_en.md)를 참고하세요.

## 핵심 기능

- URL 입력: CLI 인자 + 텍스트 파일(`--urls-file`) 동시 지원
- 저장 구조: Sway별 폴더(`날짜_제목_lookupId`)로 분리
- 파일명 처리: 한글 제목 보존, 경로 위험 문자만 치환
- 중복 방지: URL/해시 기반(`--dedupe none|url|hash|both`)
- 다운로드 복구: HTTP 504 포함 요청 실패 시 최대 3회 재시도
- 로그: Sway 단위 `result_log.json`, 실행 단위 `run_summary.json`
- 실패 목록: `failed_files.csv`(실패가 있을 때만 생성)

## 빠른 시작

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 sway_scraper.py --urls-file urls.example.txt -o output
```

## 사용 예시

단일 URL:

```bash
python3 sway_scraper.py "https://sway.cloud.microsoft/howtosway_ko-KR" -o output
```

여러 URL(인자):

```bash
python3 sway_scraper.py \
  "https://sway.cloud.microsoft/howtosway_ko-KR" \
  "https://sway.cloud.microsoft/universe_cheatsheet_ko-KR" \
  -o output
```

여러 URL(파일):

```bash
python3 sway_scraper.py --urls-file urls.txt -o output
```

인자 + 파일 병합(중복 제거):

```bash
python3 sway_scraper.py "https://sway.cloud.microsoft/howtosway_ko-KR" --urls-file urls.txt -o output
```

## 주요 옵션

- `--max-workers 8`: 병렬 다운로드 워커 수
- `--timeout 30`: HTTP 타임아웃(초)
- `--include-unknown`: 이미지/영상 외 URL도 다운로드 시도
- `--dedupe both`: 중복 정책 (`none`, `url`, `hash`, `both`)
- `--skip-export-word`: Word 내보내기 시도 비활성화

## 출력 구조

```text
output/
  20260225_제목_howtosway_ko-KR/
    images/
    videos/
    exports/
      <title>.docx   # export 허용 시
    result_log.json
    failed_files.csv # 실패가 있을 때만 생성
  download_index.json
  run_summary.json
```

- `download_index.json`: 전체 중복 인덱스
- `result_log.json`: Sway별 다운로드/내보내기 결과
- `failed_files.csv`: Sway별 실패 목록(CSV, 실패 건 존재 시에만 생성)
- `run_summary.json`: 실행 요약

## 참고

- 공개 접근 가능한 Sway 링크에서만 동작합니다.
- 작성자가 export를 차단하면 Word 저장은 실패/건너뜀으로 기록됩니다.
- 일부 영상은 외부 임베드라 직접 다운로드가 불가능할 수 있습니다.
- `urls.txt`는 민감 링크 포함 가능성이 있어 `.gitignore`에 포함되어 있습니다.

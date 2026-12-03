// 파일 내려받기 공용 모듈. 앱의 모든 파일 내려받기는 이 모듈을 거친다(AGENTS.md 「파일 내려받기」).
//
// 회사 메신저 PC 앱은 도구 창(다른 사이트 iframe) 안에서 시작된 내려받기를 취소하고 같은 주소를
// 메신저 창에서 다시 받는다. 그래서 클릭 직후 해제한 blob 주소, 그리고 세션 쿠키가 필요한 파일
// 주소로의 직접 이동은 그 앱에서만 실패한다. 일반 Chrome·Edge에서는 둘 다 되므로 개발 중에는
// 드러나지 않는다.

/**
 * blob 주소를 해제하기까지 기다리는 시간. 메신저 PC 앱이 같은 주소를 다시 받는 동안과, 사용자가
 * "다운로드 전에 저장 위치 묻기" 창에서 위치를 고르는 동안에도 주소가 살아 있어야 한다.
 */
export const OBJECT_URL_REVOKE_DELAY_MS = 5 * 60 * 1000;

/** 서버가 성공이 아닌 응답을 준 경우. 화면 문구는 `status`로 고른다(401·403이면 로그인 필요 등). */
export class DownloadError extends Error {
  readonly status: number;

  constructor(status: number) {
    super(`파일을 받지 못했습니다(HTTP ${status}).`);
    this.name = "DownloadError";
    this.status = status;
  }
}

/**
 * 서버 파일을 앱 안에서 세션 쿠키와 함께 받은 뒤 저장한다. 링크·`window.location`·`window.open`으로
 * 파일 주소에 직접 가지 않으므로 메신저 PC 앱이 다시 받아도 실패하지 않는다.
 * 파일 이름은 응답의 `Content-Disposition`(UTF-8 `filename*` 우선, 다음 `filename`)에서 읽고,
 * 없으면 `fallbackName`을 쓴다. POST로 받을 때는 `init`에 `method`·`headers`·`body`를 넘긴다.
 *
 * @throws {DownloadError} 응답이 2xx가 아닐 때(`status`에 HTTP 상태).
 */
export async function downloadFile(
  url: string,
  fallbackName: string,
  init?: RequestInit,
): Promise<void> {
  const response = await fetch(url, { credentials: "include", ...init });
  if (!response.ok) {
    throw new DownloadError(response.status);
  }
  const blob = await response.blob();
  const name = fileNameFromContentDisposition(response.headers.get("Content-Disposition"));
  saveBlob(blob, name ?? fallbackName);
}

/**
 * 브라우저에서 만든 파일(엑셀·CSV 등)을 저장한다. 숨긴 `<a download>`를 누르고, blob 주소는
 * `OBJECT_URL_REVOKE_DELAY_MS` 뒤에 해제한다.
 */
export function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.style.display = "none";
  document.body.append(link);
  try {
    link.click();
  } finally {
    link.remove();
    // 바로 해제하면 메신저 PC 앱이 같은 주소를 다시 받을 때 blob이 없어 실패한다.
    window.setTimeout(() => URL.revokeObjectURL(url), OBJECT_URL_REVOKE_DELAY_MS);
  }
}

function fileNameFromContentDisposition(header: string | null): string | null {
  if (!header) {
    return null;
  }
  // filename*=UTF-8''%EB%B3%B4%EA%B3%A0%EC%84%9C.xlsx (RFC 6266/8187, 대소문자 무시)
  const extended = /(?:^|;)\s*filename\*\s*=\s*"?([^';"\s]*)'[^']*'([^;"\s]+)/i.exec(header);
  if (extended && extended[1].toLowerCase() === "utf-8") {
    try {
      const name = decodeURIComponent(extended[2]).trim();
      if (name) {
        return name;
      }
    } catch {
      // 잘못된 퍼센트 인코딩이면 filename을 본다.
    }
  }
  // filename="report.xlsx" 또는 filename=report.xlsx
  const plain = /(?:^|;)\s*filename\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^;\s]+))/i.exec(header);
  const name = (plain?.[1]?.replace(/\\(.)/g, "$1") ?? plain?.[2] ?? "").trim();
  return name || null;
}

// 이미지를 서버에 보내고 받은 리포트를 화면에 보여 준다.
// 판정은 서버가 하며, 여기서는 리포트의 값을 읽기 쉬운 말로 옮기기만 한다.
// 프롬프트 같은 값은 누구나 꾸며 넣을 수 있으므로 HTML이 아닌 글자(textContent)로만 넣는다.
"use strict";

const $ = (id) => document.getElementById(id);
const MAX_BYTES = 20 * 1024 * 1024;

// 리포트의 값을 화면의 말로 바꾸는 표
const VERDICT = {
  generated: "AI로 생성한 이미지예요",
  edited: "AI로 편집한 이미지예요",
  unspecified: "AI를 사용한 기록이 있어요",
};
const BASIS = {
  signed_trusted: "공식 신뢰 목록에 있는 기관이 서명한 기록이에요.",
  signed_untrusted: "근거로 쓴 기록이 공식 신뢰 목록의 서명으로 보증되지는 않아요.",
  unsigned: "서명으로 확인할 수 없는 기록이라 꾸며 넣었을 수도 있어요.",
};
const C2PA = {
  trusted: "서명 확인됨 (공식 신뢰 목록)",
  valid: "서명은 유효함 (신뢰 목록에는 없음)",
  expired: "서명 인증서 만료됨",
  invalid: "검증 실패",
  not_found: "없음",
  remote: "이미지 밖에 있어 확인하지 않음",
};
const DETECTOR = { watermark: "워터마크", ai_model: "AI 모델", regeneration: "AI 재생성 흔적" };
const SKIPPED = {
  engine_disabled: "아직 연결되지 않아 확인하지 않음",
  consent_required: "외부 전송에 동의하지 않아 확인하지 않음",
  unsupported_size: "이미지가 너무 작아 확인하지 않음",
};

// 태그와 내용(글자 또는 요소)을 받아 요소를 만든다. 글자는 HTML로 해석되지 않는다.
function el(tag, ...children) {
  const node = document.createElement(tag);
  node.append(...children);
  return node;
}

// [이름, 값] 목록을 표처럼 만든다. 값이 없는 줄은 뺀다.
function table(rows) {
  const list = el("dl");
  for (const [name, value] of rows) {
    if (value) list.append(el("dt", name), el("dd", value));
  }
  return list;
}

// 제목과 문장 목록을 만든다. 문장이 없으면 아무것도 만들지 않는다.
function section(title, lines) {
  return lines.length ? [el("h3", title), el("ul", ...lines.map((line) => el("li", line)))] : [];
}

// 결과 영역을 새 내용으로 바꾼다. kind는 제목 색을 정한다.
function show(kind, ...nodes) {
  $("result").className = `result ${kind}`;
  $("result").replaceChildren(...nodes);
}

// 탐지기 하나의 결과를 한 줄 문장으로 바꾼다. 확률이 없으면 0%로 표시하지 않는다.
function detectorText(d) {
  if (d.status === "skipped") return SKIPPED[d.skip_reason] ?? "확인하지 않음";
  if (d.status === "error") return "오류로 확인하지 못함";
  // 로컬 워터마크 검사는 확률 없이 참고용 근거를 제공한다.
  if (d.detector === "watermark" && d.evidence?.length) return d.evidence.join(" ");
  if (d.probability === null) return "확률을 알 수 없음";
  return `${Math.round(d.probability * 100)}%${d.calibrated ? "" : " (보정하지 않은 값)"}`;
}

// 서버가 준 EvidenceReport 전체를 화면에 그린다.
function render(report) {
  const { confirmation, file_info: info } = report;
  const nodes = [];

  // 결론을 가장 먼저 보여 준다.
  if (confirmation) {
    nodes.push(el("h2", VERDICT[confirmation.ai_usage]), el("p", BASIS[confirmation.basis]));
  } else {
    nodes.push(
      el("h2", "파일 정보만으로는 알 수 없어요"),
      el("p", "AI 사용 기록을 찾지 못했어요. AI 이미지가 아니라는 뜻은 아니에요."),
    );
  }
  nodes[1].className = "lead";

  // 파일에서 찾은 생성 기록, C2PA, 편집 도구를 보여 준다.
  for (const item of info.generation) {
    nodes.push(el("h3", "생성 기록"), table([
      ["도구", item.tool],
      ["모델", item.model],
      ["프롬프트", item.prompt && item.prompt + (item.prompt_truncated ? "… (일부만 표시)" : "")],
      ["제외 프롬프트", item.negative_prompt],
      ["찾은 위치", item.source_field],
    ]));
  }
  const c2pa = info.c2pa;
  nodes.push(el("h3", "C2PA 출처 정보"), table([
    ["상태", C2PA[c2pa.status]],
    ["서명자", c2pa.signer],
    ["만든 프로그램", c2pa.claim_generator],
    ["서명 시각", c2pa.signed_at],
    ["작업", c2pa.actions.join(", ")],
    ["원본 유형", c2pa.digital_source_types.join(", ")],
  ]));
  nodes.push(...section("편집 도구", info.editing_tools.map(
    (t) => `${t.name}${t.has_ai_features ? " (AI 기능 있음)" : ""} · ${t.source_field}`,
  )));

  // 확정하지 못했을 때만 2계층 결과와 외부 확인 방법이 있다.
  if (report.detectors.length) {
    nodes.push(el("h3", "추가 탐지"), table(
      report.detectors.map((d) => [DETECTOR[d.detector], detectorText(d)]),
    ));
  }
  for (const check of report.optional_checks) {
    const link = el("a", "SynthID 확인 사이트 열기");
    link.href = check.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    nodes.push(el("h3", "직접 확인하기"), el("p", check.notice, " ", link));
  }

  nodes.push(
    ...section("확인한 근거", info.evidence),
    ...section("알아둘 점", report.limitations),
    ...section("에이전트에게 전달하는 안내", report.agent_guidance),
  );

  // MCP로 돌려줄 원본 데이터도 볼 수 있게 한다.
  nodes.push(el("details", el("summary", "원본 JSON"), el("pre", JSON.stringify(report, null, 2))));
  show(confirmation ? "found" : "unknown", ...nodes);
}

// 오류 문장을 결과 자리에 보여 준다.
function showError(message) {
  show("", el("h2", "분석하지 못했어요"), el("p", message));
}

// 가장 최근 요청의 번호. 늦게 도착한 이전 결과가 새 결과를 덮지 않게 한다.
let latest = 0;
let previewUrl = null;

// 이미지 파일(Blob)과 이름을 받아 미리보기를 띄우고 분석한다.
async function analyze(file, name, ticket) {
  // 앞선 미리보기는 메모리에서 지운다.
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = URL.createObjectURL(file);
  $("preview").src = previewUrl;
  $("preview").alt = `선택한 이미지: ${name}`;
  $("preview").hidden = false;
  $("hint").hidden = true;
  $("drop").classList.add("filled");
  $("name").textContent = `${name} · ${(file.size / 1024).toLocaleString("ko", { maximumFractionDigits: 0 })} KB`;

  // 너무 큰 파일은 보내지 않는다. 서버도 같은 크기를 다시 확인한다.
  if (file.size > MAX_BYTES) return showError("이미지가 20 MiB를 넘어 분석할 수 없습니다.");

  show("", el("h2", "확인하고 있어요"));
  const response = await fetch("/analyze", { method: "POST", body: file });
  const body = await response.json();
  if (ticket !== latest) return;
  if (response.ok) render(body);
  else showError(body.detail);
  // 좁은 화면에서는 결과가 아래에 있으므로 보이게 옮긴다.
  $("result").focus({ preventScroll: true });
  if (matchMedia("(max-width: 760px)").matches) $("result").scrollIntoView();
}

// 이미지를 준비하는 함수를 실행하고, 서버에 연결하지 못한 경우를 알린다.
async function start(getImage) {
  const ticket = ++latest;
  try {
    const [file, name] = await getImage();
    if (ticket === latest) await analyze(file, name, ticket);
  } catch {
    if (ticket === latest) showError("서버에 연결하지 못했어요. 서버가 켜져 있는지 확인하세요.");
  }
}

// 파일 선택. 값을 비워 같은 파일도 다시 고를 수 있게 한다.
$("file").addEventListener("change", (event) => {
  const file = event.target.files[0];
  if (file) start(async () => [file, file.name]);
  event.target.value = "";
});

// 끌어다 놓기. 영역 밖에 놓아도 브라우저가 이미지로 이동하지 않게 화면 전체에서 받는다.
addEventListener("dragover", (event) => {
  event.preventDefault();
  $("drop").classList.add("over");
});
addEventListener("dragleave", (event) => {
  if (!event.relatedTarget) $("drop").classList.remove("over");
});
addEventListener("drop", (event) => {
  event.preventDefault();
  $("drop").classList.remove("over");
  const file = event.dataTransfer.files[0];
  if (file) start(async () => [file, file.name]);
});

// 예시 버튼: 서버에서 예시 이미지를 받아 실제 파일과 똑같이 분석한다.
for (const button of document.querySelectorAll("[data-sample]")) {
  button.addEventListener("click", () => start(async () => {
    const response = await fetch(`/samples/${button.dataset.sample}`);
    return [await response.blob(), `예시: ${button.textContent}`];
  }));
}

"""What the build spinner shows, from the lines its callers write to its stdin. No raylib here.

Status wire format (see common/spinner.py): one message per line. A bare integer is the
progress in percent. Any other line is text. Only the human-written messages in _RULES are shown,
as short labels in the language of LanguageSetting (Korean unless main_en); everything else (SCons commands, file names, the "USB eGPU model" header
line) stays in the build log.
"""
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from openpilot.system.ui.lib import ionpilot_lang as lang

DEFAULT_LABEL = "시작 준비 중"
DEFAULT_LABEL_EN = "Getting ready"
MOTTOS = (
  "부품이 도착하는 중",
  "상자를 푸는 중",
  "부품을 제자리에 놓는 중",
  "회로를 연결하는 중",
  "용접 마무리 중",
  "품질 검사 중",
  "조립 완료, 출발!",
)
MOTTOS_EN = (
  "Parts are arriving",
  "Unpacking the boxes",
  "Putting the parts in place",
  "Connecting the circuits",
  "Finishing the welds",
  "Checking quality",
  "Assembly complete. Let's go!",
)
BUILD_MOTTO = 3
BOOT_MOTTOS = (
  "전원 켜는 중",
  "센서를 깨우는 중",
  "카메라를 확인하는 중",
  "주행 준비 중",
  "준비 완료",
)
BOOT_MOTTOS_EN = (
  "Powering on",
  "Waking up the sensors",
  "Checking the cameras",
  "Getting ready to drive",
  "Ready",
)
BOOT_CHECKPOINTS = ("spinner:sensors", "spinner:camera", "spinner:road-ui")

# The wheel swings like steering left and right; sine eases at both ends.
SWING_DEGREES = 22.0
SWING_PERIOD = 2.0

# Wheel centre on the symbol canvas, as fractions. The brand grid centres the mark's bounding box,
# and the wheel centre sits 0.31 above it (brand source/geom.py: place() on GEOM, GRID_R 46).
WHEEL_CENTER = (0.5, 0.49686)

INDETERMINATE_FRACTION = 0.3

ERROR = "error"
STAGE = "stage"
COMPILE = "compile"

# (pattern, kind, Korean label, English label). Labels may use the pattern's named groups. A "pct" group sets the bar;
# a "detail" group is shown verbatim under the label.
_RULES: list[tuple[re.Pattern, str, str, str]] = [(re.compile(p), kind, ko, en) for p, kind, ko, en in (
  (r"^Checking precompiled model$", STAGE, "eGPU 모델 확인 중", "Checking eGPU model"),
  (r"^Downloading (precompiled model )?(?P<pct>\d+)%$", STAGE, "eGPU 모델 받는 중", "Downloading eGPU model"),
  (r"^Validating precompiled model$", STAGE, "eGPU 모델 검사 중", "Validating eGPU model"),
  (r"^Waiting for USB · (?P<s>\d+)s$", STAGE, "eGPU 연결 기다리는 중 · {s}초", "Waiting for eGPU - {s}s"),
  (r"^Checking GPU · (?P<n>\d+/\d+)", STAGE, "GPU 확인 중 · {n}", "Checking GPU - {n}"),
  (r"^USB eGPU transient readiness error: .*\((?P<n>\d+/\d+)\)$", STAGE, "GPU 준비 기다리는 중 · 다시 시도 {n}", "Waiting for GPU - retry {n}"),
  (r"^USB eGPU not ready for optional model compilation", STAGE, "eGPU 준비 안 됨 · 기본 모델로 시작", "eGPU not ready - starting with the default model"),
  (r"^Compiling · (?P<t>\d+:\d+) · keep ignition on$", COMPILE, "eGPU 모델 컴파일 중 · {t} · 시동을 켜 두세요",
   "Compiling eGPU model - {t} - keep the ignition on"),
  (r"^USB eGPU PCIe link not ready; .*\((?P<n>\d+/\d+)\)$", STAGE, "eGPU 연결 기다리는 중 · 다시 시도 {n}", "Waiting for eGPU - retry {n}"),
  (r"^USB eGPU model unavailable", STAGE, "eGPU 모델 없음 · 기본 모델로 시작", "No eGPU model - starting with the default model"),
  (r"^Waiting for network \(.*\); retrying in (?P<s>\d+)s$", STAGE, "네트워크 기다리는 중 · {s}초 뒤 다시 시도", "Waiting for network - retrying in {s}s"),
  (r"^checking model and runtime package$", STAGE, "eGPU 모델 확인 중", "Checking eGPU model"),
  (r"^installing verified eGPU runtime package$", STAGE, "eGPU 모델 설치 중", "Installing eGPU model"),
  (r"^verified model and runtime installed", STAGE, "eGPU 모델 설치됨", "eGPU model installed"),
  (r"^(compiled|ready)$", STAGE, "eGPU 모델 준비됨", "eGPU model ready"),
  (r"^model rejected after an earlier runtime failure", STAGE, "eGPU 모델 거부됨 · 기본 모델로 시작", "eGPU model rejected - starting with the default model"),
  (r"^Repairing empty build files", STAGE, "빈 빌드 파일 정리 · 다시 빌드 중", "Cleaning empty build files - rebuilding"),
  (r"^SCons cache lock failed", ERROR, "빌드 캐시를 쓸 수 없어요", "Can't use the build cache"),
  (r"^registering device - (?P<detail>serial: .*)$", STAGE, "기기 등록 중", "Registering device"),
  (r"^registering device$", STAGE, "기기 등록 중", "Registering device"),
)]

# Glyphs the spinner loads from the Pretendard TTF: printable ASCII for numbers, the English labels and verbatim
# English errors, plus every character of the Korean labels.
GLYPHS = frozenset(map(chr, range(32, 127))) | frozenset(DEFAULT_LABEL + "".join(MOTTOS + BOOT_MOTTOS) + "".join(ko for _, _, ko, _ in _RULES))


@dataclass
class SpinnerStatus:
  progress: int | None = None
  label: str = ""  # "": the language's default label
  detail: str = ""
  error: list[str] = field(default_factory=list)
  language: str = lang.KO  # LanguageSetting: main_ko | main_en
  motto_rank: int = -1
  boot_rank: int = 0
  compiling: bool = False

  @property
  def motto(self) -> str:
    return self.build_caption()

  def build_caption(self, *, finished: bool = False) -> str:
    mottos = MOTTOS_EN if self.language == lang.EN else MOTTOS
    if finished:
      return mottos[-1]
    if self.compiling:
      return self.label
    return mottos[BUILD_MOTTO if self.motto_rank < 0 else self.motto_rank]

  def boot_caption(self, *, finished: bool = False) -> str:
    mottos = BOOT_MOTTOS_EN if self.language == lang.EN else BOOT_MOTTOS
    return mottos[-1 if finished else self.boot_rank]

  def __post_init__(self):
    self.language = lang.normalize(self.language)
    if not self.label:
      self.label = DEFAULT_LABEL_EN if self.language == lang.EN else DEFAULT_LABEL

  def feed(self, line: str) -> None:
    line = line.strip()
    if line.isdigit():
      self.compiling = False
      self.progress = min(int(line), 100)
      self.motto_rank = max(self.motto_rank, BUILD_MOTTO + min(2, 3 * self.progress // 100))
      return

    for pattern, kind, ko, en in _RULES:
      template = en if self.language == lang.EN else ko
      match = pattern.search(line)
      if match is None:
        continue
      groups = match.groupdict()
      label = template.format(**groups)
      if kind == ERROR:
        self.error = [line]
      else:
        self.error = []
        if label != self.label:
          # A new phase has no known progress until it reports one.
          self.progress = None
      self.compiling = kind == COMPILE
      self.label = label
      self.detail = groups.get("detail") or ""
      if ko == "eGPU 모델 설치 중":
        self.motto_rank = max(self.motto_rank, 2)
      if groups.get("pct") is not None:
        self.progress = min(int(groups["pct"]), 100)
        self.motto_rank = max(self.motto_rank, 0)
      return


def swing_angle(t: float) -> float:
  """Wheel rotation in degrees at time t (s). Positive turns clockwise (right) on screen."""
  return SWING_DEGREES * math.sin(2 * math.pi * t / SWING_PERIOD)


def indeterminate_span(t: float, fraction: float = INDETERMINATE_FRACTION) -> tuple[float, float]:
  """Start and end (0..1) of the bar segment when progress is unknown. It moves with the wheel."""
  start = (1.0 - fraction) * (0.5 + 0.5 * math.sin(2 * math.pi * t / SWING_PERIOD))
  return start, start + fraction


def wrap_words(text: str, width_of: Callable[[str], float], max_width: float) -> list[str]:
  """Greedy word wrap that keeps every character; words wider than a line are split."""
  lines: list[str] = []
  for paragraph in text.split("\n"):
    line = ""
    for word in paragraph.split():
      candidate = f"{line} {word}" if line else word
      if width_of(candidate) <= max_width:
        line = candidate
        continue
      if line:
        lines.append(line)
      line = ""
      for char in word:
        if line and width_of(line + char) > max_width:
          lines.append(line)
          line = ""
        line += char
    lines.append(line)
  return lines

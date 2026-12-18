from openpilot.oniq.update.apply import ApplyState, Phase, Staged, choose_later, confirm, estimate, phase

A = Staged("release", "a" * 40, "1.0.2")
B = Staged("release", "b" * 40, "1.0.3")


def test_phases():
  state = ApplyState()
  assert phase(state, None, True) == Phase.NOT_READY
  assert phase(state, A, False) == Phase.READY      # driving: the notice only, no question
  assert phase(state, A, True) == Phase.PROMPTED
  assert phase(confirm(state, A, True), A, True) == Phase.APPLYING
  assert confirm(state, A, False) == state and confirm(state, None, True) == state


def test_later_is_per_build():
  state = choose_later(ApplyState(), A)
  assert phase(state, A, True) == Phase.READY
  assert phase(state, B, True) == Phase.PROMPTED  # a new build asks again


def test_later_remembers_every_dismissed_build():
  """Dismiss A, then B is staged and dismissed, then A is restaged in the same UI session: A is not asked again."""
  state = choose_later(ApplyState(), A)
  state = choose_later(state, B)
  assert phase(state, A, True) == Phase.READY
  assert phase(state, B, True) == Phase.READY


def test_later_does_nothing_while_applying_or_without_a_build():
  applying = confirm(ApplyState(), A, True)
  assert choose_later(applying, A) == applying
  assert choose_later(ApplyState(), None) == ApplyState()


def test_estimate():
  assert estimate(Staged("release", "a" * 40, needs_build=False)) == (1, 3)
  assert estimate(Staged("release", "a" * 40, needs_build=True)) == (10, 30)

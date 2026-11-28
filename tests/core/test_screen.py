from untitled3000.core.screen import fit_on_screen, reachable

PRIMARY = (0, 0, 2560, 1392)
LEFT = (-1440, 0, 1440, 2512)  # portrait monitor left of the primary


def test_window_on_a_connected_monitor_stays() -> None:
    r = (-1000, 500, 400, 600)
    assert reachable(r, [PRIMARY, LEFT])
    assert fit_on_screen(r, [PRIMARY, LEFT]) == r


def test_window_on_an_unplugged_monitor_comes_back_to_the_primary() -> None:
    r = (-1000, 500, 400, 600)  # was on LEFT, which is gone now
    assert not reachable(r, [PRIMARY])
    assert fit_on_screen(r, [PRIMARY]) == (40, 40, 400, 600)


def test_title_bar_must_be_reachable_not_just_any_corner() -> None:
    # only the bottom of the window peeks onto the primary display from above
    r = (100, -900, 500, 1000)
    assert not reachable(r, [PRIMARY])
    assert fit_on_screen(r, [PRIMARY])[:2] == (40, 40)


def test_too_big_windows_are_shrunk_to_the_primary_display() -> None:
    r = (9000, 9000, 4000, 3000)
    x, y, w, h = fit_on_screen(r, [PRIMARY, LEFT], primary=0)
    assert (x, y) == (40, 40) and w <= 2560 - 80 and h <= 1392 - 80


def test_primary_index_selects_the_display() -> None:
    r = (9000, 9000, 300, 200)
    assert fit_on_screen(r, [LEFT, PRIMARY], primary=1) == (40, 40, 300, 200)
    assert fit_on_screen(r, []) == r

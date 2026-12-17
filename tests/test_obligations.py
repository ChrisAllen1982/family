"""Test obligation calendar storage."""

from datetime import date

from custom_components.family.obligations import ObligationsCalendar


def test_add_and_clear_obligations_inclusive():
    """Clear an inclusive range while preserving dates outside it."""
    calendar = ObligationsCalendar()
    calendar.add_obligation("2026-01-01", "School")
    calendar.add_obligation(date(2026, 1, 2), "Dentist")
    calendar.add_obligation(date(2026, 1, 3), "Training")
    calendar.add_obligation(date(2026, 1, 4), "Practice")

    assert calendar.clear_obligations("2026-01-02", "2026-01-03") == 2
    assert calendar.get() == {
        date(2026, 1, 1): ["School"],
        date(2026, 1, 4): ["Practice"],
    }

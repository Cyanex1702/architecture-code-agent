"""QuestionComponent: fraction question domain model, parser, and 6th-grade curriculum."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction


def parse_fraction_value(raw: str) -> Fraction:
    """Parse an integer, mixed number ('1 1/2'), or fraction ('3/4') into a Fraction."""
    if not isinstance(raw, str):
        raise ValueError("Answer must be a string.")
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Answer cannot be empty.")

    parts = cleaned.split()
    if len(parts) == 2 and "/" in parts[1]:
        whole = int(parts[0])
        num_s, den_s = parts[1].split("/", 1)
        num = int(num_s)
        den = int(den_s)
        if den <= 0 or num < 0:
            raise ValueError("Invalid mixed fraction.")
        frac = Fraction(num, den)
        return Fraction(whole, 1) - frac if whole < 0 else Fraction(whole, 1) + frac

    if "/" in cleaned:
        pieces = cleaned.split("/")
        if len(pieces) != 2:
            raise ValueError("Invalid fraction format.")
        num = int(pieces[0].strip())
        den = int(pieces[1].strip())
        if den == 0:
            raise ZeroDivisionError("Denominator cannot be zero.")
        if den < 0:
            raise ValueError("Denominator must be positive.")
        return Fraction(num, den)

    return Fraction(int(cleaned), 1)


def format_fraction(value: Fraction) -> str:
    """Format a Fraction in canonical lowest terms ('3/4' or '2')."""
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


@dataclass(slots=True)
class Question:
    """UML Question entity (ClassDiagram / SequenceDiagram1 / SequenceDiagram2)."""

    id: str
    prompt: str
    answer: str
    options: list[str] = field(default_factory=list)
    explanation: str = ""
    topic: str = "Fractions"
    points: int = 10

    def __post_init__(self) -> None:
        if not self.id or not self.id.strip():
            raise ValueError("Question id is required.")
        if not self.prompt or not self.prompt.strip():
            raise ValueError("Question prompt is required.")
        canonical = format_fraction(parse_fraction_value(self.answer))
        self.answer = canonical
        if len(self.options) < 2:
            raise ValueError("Question must provide at least 2 options.")
        normalized_opts = [opt.strip() for opt in self.options if opt and opt.strip()]
        if not any(self._equals_target(opt) for opt in normalized_opts):
            raise ValueError("Question options must include a mathematically correct choice.")
        self.options = normalized_opts

    def _equals_target(self, candidate: str) -> bool:
        try:
            return parse_fraction_value(candidate) == parse_fraction_value(self.answer)
        except (ValueError, ZeroDivisionError):
            return False

    def get_prompt(self) -> str:
        """Return question prompt text."""
        return self.prompt

    def getPrompt(self) -> str:  # noqa: N802 - UML ClassDiagram camelCase alias
        return self.get_prompt()

    def get_options(self) -> list[str]:
        """Return defensive copy of multiple-choice options."""
        return list(self.options)

    def getOptions(self) -> list[str]:  # noqa: N802 - UML ClassDiagram camelCase alias
        return self.get_options()

    def check_answer(self, submitted: str) -> bool:
        """Return True if submitted fraction equals the canonical answer (e.g. '2/4' == '1/2')."""
        try:
            parsed = parse_fraction_value(submitted)
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError(f"Enter a valid fraction such as '3/4' or integer: {exc}") from exc
        return parsed == parse_fraction_value(self.answer)


def default_curriculum() -> list[Question]:
    """Return deterministic 6th-grade Space Fractions question bank."""
    return [
        Question(
            id="Q-01",
            prompt="Warp tank A is 1/4 full and tank B transfers 2/4 more. Total fuel?",
            answer="3/4",
            options=["1/2", "3/4", "3/8", "1"],
            explanation="Same denominator: 1/4 + 2/4 = 3/4.",
            topic="Addition (Like Denominators)",
        ),
        Question(
            id="Q-02",
            prompt="Compute thruster ratio: 1/2 + 1/3",
            answer="5/6",
            options=["2/5", "5/6", "1/6", "3/5"],
            explanation="Common denominator 6: 3/6 + 2/6 = 5/6.",
            topic="Addition (Unlike Denominators)",
        ),
        Question(
            id="Q-03",
            prompt="Oxygen reserve drops from 5/6 by 1/2 during EVA. Remaining reserve?",
            answer="1/3",
            options=["1/3", "4/4", "2/3", "1/6"],
            explanation="5/6 - 3/6 = 2/6, which simplifies to 1/3.",
            topic="Subtraction & Simplifying",
        ),
        Question(
            id="Q-04",
            prompt="Solar array outputs 3/4 of max power across 2/3 of panels. Net output?",
            answer="1/2",
            options=["5/7", "1/2", "6/7", "9/8"],
            explanation="Multiply numerators and denominators: (3*2)/(4*3) = 6/12 = 1/2.",
            topic="Multiplication",
        ),
        Question(
            id="Q-05",
            prompt="Divide 3/4 liter of coolant into 1/8 liter cells. How many cells?",
            answer="6",
            options=["3/32", "6", "4", "8"],
            explanation="Multiply by the reciprocal: (3/4) * (8/1) = 24/4 = 6.",
            topic="Division by Fractions",
        ),
        Question(
            id="Q-06",
            prompt="Simplify navigation vector ratio 18/24 to lowest terms:",
            answer="3/4",
            options=["2/3", "3/4", "6/8", "9/10"],
            explanation=(
                "Divide numerator and denominator by GCD 6: 18/24 = 3/4 (6/8 is also equivalent)."
            ),
            topic="Equivalent Fractions",
        ),
        Question(
            id="Q-07",
            prompt="Compute orbital burn adjustment: 7/8 - 3/4",
            answer="1/8",
            options=["1/8", "4/4", "1/4", "5/8"],
            explanation="Convert 3/4 to 6/8, then 7/8 - 6/8 = 1/8.",
            topic="Subtraction",
        ),
        Question(
            id="Q-08",
            prompt="Compute cargo ration split: (2/5) / (4/15)",
            answer="3/2",
            options=["8/75", "2/3", "3/2", "6/5"],
            explanation="Multiply by reciprocal: (2/5) * (15/4) = 30/20 = 3/2.",
            topic="Division",
        ),
        Question(
            id="Q-09",
            prompt="Combine two shield capacitors charged to 3/5 and 7/10:",
            answer="13/10",
            options=["1", "10/15", "13/10", "11/10"],
            explanation="3/5 = 6/10, and 6/10 + 7/10 = 13/10 (or 1 3/10).",
            topic="Improper Fractions",
        ),
        Question(
            id="Q-10",
            prompt="A rover travels 5/6 km per minute for 3/5 of a minute. Distance?",
            answer="1/2",
            options=["1/2", "8/11", "25/18", "3/6"],
            explanation="(5/6) * (3/5) = 15/30 = 1/2 km.",
            topic="Word Problem Multiplication",
        ),
    ]

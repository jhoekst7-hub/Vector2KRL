"""Built-in artwork available in the desktop and browser applications."""

from pathlib import Path


SAMPLES = {
    "Tennessee Power T": "tennessee-power-t.svg",
    "Applied Engineering challenge coin": "ut-applied-engineering.svg",
    "Motion Lab logo": "motion-lab.svg",
    "ACE logo (image)": "ace.png",
}


def sample_path(name: str) -> Path:
    """Return the path for a known bundled artwork choice."""
    return Path(__file__).resolve().parent / SAMPLES[name]

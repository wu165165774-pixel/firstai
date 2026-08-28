"""Read-only, repeatable benchmark tools for novel generation quality."""

from .fixtures import build_chapter_fixture, build_scenarios
from .schemas import (
    BenchmarkAggregate,
    BenchmarkReport,
    BenchmarkSampleReport,
    BlindReviewPacket,
    BlindReviewSample,
    HumanRating,
)
from .service import BenchmarkProvider, BenchmarkService

__all__ = [
    "BenchmarkAggregate",
    "BenchmarkProvider",
    "BenchmarkReport",
    "BenchmarkSampleReport",
    "BenchmarkService",
    "BlindReviewPacket",
    "BlindReviewSample",
    "HumanRating",
    "build_chapter_fixture",
    "build_scenarios",
]

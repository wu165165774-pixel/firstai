"""Read-only, repeatable benchmark tools for novel generation quality."""

from .book_briefs import build_fixed_book_brief
from .fixtures import SUPPORTED_FIXTURE_PROFILES, build_chapter_fixture, build_scenarios
from .schemas import (
    BenchmarkAggregate,
    BenchmarkReport,
    BenchmarkSampleReport,
    BlindReviewPacket,
    BlindReviewSample,
    FixedBookBriefFixture,
    HumanRating,
    SUPPORTED_BOOK_BRIEF_PROFILES,
)
from .service import BenchmarkProvider, BenchmarkService

__all__ = [
    "BenchmarkAggregate",
    "BenchmarkProvider",
    "BenchmarkReport",
    "BenchmarkSampleReport",
    "BenchmarkService",
    "FixedBookBriefFixture",
    "SUPPORTED_BOOK_BRIEF_PROFILES",
    "SUPPORTED_FIXTURE_PROFILES",
    "BlindReviewPacket",
    "BlindReviewSample",
    "HumanRating",
    "build_fixed_book_brief",
    "build_chapter_fixture",
    "build_scenarios",
]

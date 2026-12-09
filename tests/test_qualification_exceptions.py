"""Tests for qualification validation exception hierarchy."""

from __future__ import annotations

import pytest

from integrations.qualification.exceptions import (
    EvidenceRegistryError,
    QualificationInputError,
    QualificationOutputError,
    QualificationSemanticError,
    QualificationValidationError,
)


SPECIALIZED_EXCEPTIONS = [
    QualificationInputError,
    EvidenceRegistryError,
    QualificationOutputError,
    QualificationSemanticError,
]


@pytest.mark.parametrize("exc_cls", SPECIALIZED_EXCEPTIONS)
def test_specialized_exception_inherits_from_base(exc_cls: type[Exception]) -> None:
    assert issubclass(exc_cls, QualificationValidationError)
    assert issubclass(exc_cls, Exception)


def test_base_exception_inherits_from_exception() -> None:
    assert issubclass(QualificationValidationError, Exception)
    assert not issubclass(QualificationValidationError, type("X", (Exception,), {}))


@pytest.mark.parametrize("exc_cls", SPECIALIZED_EXCEPTIONS)
def test_exception_message_preserved(exc_cls: type[QualificationValidationError]) -> None:
    message = f"boom: {exc_cls.__name__}"
    exc = exc_cls(message)
    assert str(exc) == message


@pytest.mark.parametrize("exc_cls", SPECIALIZED_EXCEPTIONS)
def test_specialized_exception_can_be_caught_by_base(
    exc_cls: type[QualificationValidationError],
) -> None:
    with pytest.raises(QualificationValidationError) as caught:
        raise exc_cls("invalid")
    assert isinstance(caught.value, exc_cls)
    assert str(caught.value) == "invalid"


def test_base_exception_can_be_raised_and_caught() -> None:
    with pytest.raises(QualificationValidationError, match="base"):
        raise QualificationValidationError("base")

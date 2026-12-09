"""Domain-specific exceptions for the AI qualification validation layer."""


class QualificationValidationError(Exception):
    """Base exception for qualification validation failures."""


class QualificationInputError(QualificationValidationError):
    """Invalid server-prepared qualification input."""


class EvidenceRegistryError(QualificationValidationError):
    """Invalid evidence registry or registry integrity failure."""


class QualificationOutputError(QualificationValidationError):
    """Invalid LLM output structure or schema."""


class QualificationSemanticError(QualificationValidationError):
    """Structurally valid output that violates semantic contract rules."""


class QualificationProviderError(QualificationValidationError):
    """Base exception for provider-side qualification failures."""


class QualificationProviderConfigError(QualificationProviderError):
    """Provider is misconfigured (missing model/key/etc.)."""


class QualificationProviderAuthError(QualificationProviderError):
    """Provider authentication/authorization failed."""


class QualificationProviderQuotaError(QualificationProviderError):
    """Provider quota/rate-limit/billing limit reached."""


class QualificationProviderTimeoutError(QualificationProviderError):
    """Provider request timed out."""


class QualificationProviderNetworkError(QualificationProviderError):
    """Provider network/transport failure."""


class QualificationProviderResponseError(QualificationProviderError):
    """Provider returned empty/malformed/unusable response."""

class QualificationPersistenceError(QualificationValidationError):
    """Invalid persistence request or identity mismatch for qualification persistence."""


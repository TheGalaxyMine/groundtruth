"""Errors raised by reporting. Nothing is half-written when one is raised."""


class ReportingError(Exception):
    """A run cannot be exported or compared, or a nightly step failed."""


class AlertDeliveryError(ReportingError):
    """The configured destination refused an alert. The alert went to the local file instead."""

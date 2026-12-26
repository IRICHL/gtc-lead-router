class DeliveryError(Exception):
    """A definite failure; no successful delivery was acknowledged."""


class DeliveryUncertain(DeliveryError):
    """The destination may have accepted the write; reconcile before retrying."""

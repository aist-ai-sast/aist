from requests.exceptions import InvalidURL

from aist.integrations.dast_endpoint_policy import ValidatedDastEndpoint
from aist.integrations.outbound import Origin, PinnedOriginAdapter


def dast_gateway_adapter(endpoint: ValidatedDastEndpoint, *, trusted_vpn: bool, **kwargs) -> PinnedOriginAdapter:
    """
    The transport that keeps every request on the approved gateway origin.

    Directly it connects to the addresses the DAST endpoint policy approved, checking TLS against
    the gateway name; through a trusted VPN the session's proxy carries the request.
    """
    if not trusted_vpn and not endpoint.addresses:
        msg = "A direct DAST transport requires approved addresses"
        raise InvalidURL(msg)
    addresses = () if trusted_vpn else endpoint.addresses
    return PinnedOriginAdapter(Origin.of(endpoint.url), lambda: addresses, **kwargs)

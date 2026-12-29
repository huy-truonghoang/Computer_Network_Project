"""Build the SafeSearch CNAME answer for an allowed DNS query."""

import dns.flags
import dns.message
import dns.rcode
import dns.rdatatype
import dns.rrset

from .transport import forward_udp, make_reply


def make_cname_reply(
    query: dns.message.Message,
    target: str,
    upstream: tuple[str, int],
) -> dns.message.Message:
    question = query.question[0]
    if question.rdtype in (dns.rdatatype.HTTPS, dns.rdatatype.SVCB):
        # Return empty NODATA (NOERROR + RA) so Chromium/Edge fall back cleanly to A/AAAA SafeSearch CNAME.
        return make_reply(query, dns.rcode.NOERROR)
    response = make_reply(query, dns.rcode.NOERROR)
    ttl = 60
    target_reply = None
    if question.rdtype != dns.rdatatype.CNAME:
        target_query = dns.message.make_query(target, question.rdtype, question.rdclass)
        target_reply = forward_udp(target_query, upstream)
        if target_reply.rcode() != dns.rcode.NOERROR or target_reply.flags & dns.flags.TC:
            return make_reply(query, dns.rcode.SERVFAIL)
        ttl = min(ttl, min((rrset.ttl for rrset in target_reply.answer), default=ttl))

    alias = dns.rrset.from_text(question.name, ttl, question.rdclass, "CNAME", target)
    response.answer.append(alias)
    if target_reply is not None:
        response.answer.extend(target_reply.answer)
        response.authority.extend(target_reply.authority)
    return response

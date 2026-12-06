# Widget releases

Download widget.tar.gz and widget.tar.gz.asc from the release page. Obtain the
maintainer's public key from the independently published security policy and
check its fingerprint against that policy before importing it.

Run `gpg --verify widget.tar.gz.asc widget.tar.gz`. Accept the release asset only
if GPG reports a good signature from that expected key. Reject an invalid
signature or an unexpected key.

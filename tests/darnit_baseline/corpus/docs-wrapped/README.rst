tinyq
=====

Dependencies
------------

We manage dependencies with pip-tools; each library is pinned in
requirements.txt and updated weekly by Renovate after review.

Testing
-------

To run the full
test suite locally before opening a pull request, execute pytest.

Release Verification
--------------------

How to verify each
release signature with cosign or GPG::

    cosign verify-blob tinyq-1.4.0.tar.gz --bundle tinyq-1.4.0.tar.gz.sigstore.json

End of Support
--------------

Versions reaching end of
support stop receiving security patches three months after release.

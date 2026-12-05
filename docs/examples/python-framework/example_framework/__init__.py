"""Example Framework - Full Python Implementation (Historical Conceptual Example).

NOTE: This package is a historical conceptual illustration of an imperative
Python approach, NOT a runnable darnit plugin or current
``ComplianceImplementation`` reference. For current plugin examples, see
``packages/darnit-hello/`` (minimal supported plugin), ``packages/darnit-amber/``
and ``packages/darnit-gittuf/`` (custom Python ``register_handlers()``
patterns), and ``docs/packaging-plugins.md``.

Compare this with the TOML-only version in ../declarative-framework/
to see the difference in complexity and code required.
"""

__version__ = "1.0.0"


def register():
    """Historical entry-point illustration (returns ``ExampleFrameworkImplementation``).

    NOTE: ``ExampleFrameworkImplementation`` does not satisfy the current
    ``darnit.core.plugin.ComplianceImplementation`` protocol; see
    ``packages/darnit-hello/`` for a runnable ``register()`` entry point.
    """
    from .implementation import ExampleFrameworkImplementation
    return ExampleFrameworkImplementation()

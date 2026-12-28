# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Configuration operations for IDP SDK."""

import logging
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from idp_sdk._core.call_scope import isolated_calls
from idp_sdk._core.naming import resolve_config_profile
from idp_sdk.exceptions import (
    IDPProcessingError,
    IDPResourceNotFoundError,
    IDPValidationError,
)
from idp_sdk.models import (
    ConfigActivateResult,
    ConfigBootstrapResult,
    ConfigCreateResult,
    ConfigDeleteResult,
    ConfigDownloadResult,
    ConfigListResult,
    ConfigMigrateResult,
    ConfigRevisionInfo,
    ConfigRevisionListResult,
    ConfigSyncBdaResult,
    ConfigUploadResult,
    ConfigValidationResult,
    ConfigVersionInfo,
)

if TYPE_CHECKING:
    # Type-only. `idp_common` is imported lazily inside every method that needs it —
    # the CLI pays that import cost per command — so this must not become a runtime
    # import. It is here so the ONE call that decides whether a destructive
    # blueprint cleanup proceeds is checkable: with `manager` inferred as Unknown,
    # a wrong argument shape at that call site produced a `TypeError` the outer
    # handler turned into `success=False`, i.e. a false refusal of *every* cleanup,
    # and both the suite and basedpyright were silent.
    from idp_common.config.configuration_manager import ConfigurationManager

logger = logging.getLogger(__name__)


def _failed_cleanup_arns(cleanup: dict) -> list:
    """The ARNs an orphaned-blueprint cleanup tried and failed to delete.

    `cleanup_orphaned_blueprints` returns one `details` entry per blueprint it
    attempted, each carrying `name`, `arn` and a `status` of `"deleted"` or
    `"failed"`. A blueprint it could not delete is still an orphan afterwards, and
    the ARN is the only way to find it — no project-scoped read will ever show it
    again, which is the premise #1194 rests on. So the failed entries are the ones
    a caller needs.

    Defensive about the shape rather than subscripting: this is the error path of a
    destructive operation, and a `KeyError` raised while reporting a partial failure
    would replace the report with a stack trace. An entry with no `arn` is dropped
    rather than rendered as `None`.
    """
    return [
        entry["arn"]
        for entry in (cleanup.get("details") or [])
        if isinstance(entry, dict)
        and entry.get("status") == "failed"
        and entry.get("arn")
    ]


@isolated_calls
class ConfigOperation:
    """Configuration management operations.

    Every public method runs inside ``deployment_env.isolated()``
    (``isolated_calls``), and the stack's configuration table, bucket and Region
    are bound there (``_configure_config_env``), never in ``os.environ``. So one
    process can run operations for several stacks or Regions, from several threads
    at once, without one call reading another's values.
    """

    def __init__(self, client):
        self._client = client

    def _resolved_region(self):
        """The Region these operations reach: ``idp_sdk.resolve_region``'s answer.

        ``--region`` when given, else boto3's default session, else ``AWS_REGION``.
        The last is the case that needs this: boto3 does not read ``AWS_REGION``,
        so a client built with the client's own ``None`` would find no Region.
        """
        from idp_sdk._core.region import resolve_region

        return resolve_region(self._client._region)

    def _cloudformation_client(self):
        """The CloudFormation client every stack lookup here uses."""
        import boto3

        return boto3.client("cloudformation", region_name=self._resolved_region())

    def _lookup_stack_resources(self, stack_name: str, logical_ids) -> dict:
        """Physical IDs for the requested logical IDs, in one read.

        From the host's Parameter Store contract when it publishes all of them,
        otherwise in one pass over the stack (``stack_info.stack_resources``).
        """
        from idp_sdk._core.stack_info import stack_resources

        return stack_resources(
            stack_name,
            self._resolved_region(),
            logical_ids,
            cfn=self._cloudformation_client(),
        )

    def _get_config_table(self, stack_name: str) -> str:
        """Look up the ConfigurationTable physical resource ID for a stack.

        Returns the physical resource ID.
        Raises IDPResourceNotFoundError if not found.
        """
        config_table = self._lookup_stack_resources(
            stack_name, {"ConfigurationTable"}
        ).get("ConfigurationTable")

        if not config_table:
            raise IDPResourceNotFoundError(
                f"ConfigurationTable not found in stack '{stack_name}'"
            )

        return config_table

    def _stored_patterns(
        self, stack_name: str, config_version: str, user_config: Any
    ) -> List[Any]:
        """The patterns the target profile and the default profile already store,
        when the file carries one validation would otherwise report.

        Saving a profile does not refuse a pattern either of them already holds on
        the same entry (``ConfigurationManager._reject_invalid_patterns``), which
        is how a downloaded profile holding a pattern classes discovery wrote, or
        one stored before the check existed, can be uploaded again. Read only when
        the file has a pattern to report, so an upload with none makes no extra
        reads. A read that fails leaves the list empty: every pattern is then
        checked, which can refuse an upload the save would accept but never
        accepts one it would refuse.
        """
        from idp_common.config.stored_patterns import (
            pattern_refusals,
            stored_pattern_values,
        )

        if not pattern_refusals(user_config):
            return []
        try:
            from idp_common.config.configuration_manager import ConfigurationManager
            from idp_common.config.constants import (
                CONFIG_TYPE_CONFIG,
                DEFAULT_VERSION,
            )

            self._configure_config_env(stack_name)
            manager = ConfigurationManager(region=self._client._region)
            versions = [config_version]
            if config_version != DEFAULT_VERSION:
                versions.append(DEFAULT_VERSION)
            return stored_pattern_values(
                *(
                    manager.get_raw_configuration(CONFIG_TYPE_CONFIG, v)
                    for v in versions
                )
            )
        except Exception:  # noqa: BLE001 - the stricter check still runs
            logger.warning(
                "Could not read the stored profiles' patterns; checking every "
                "pattern in the file",
                exc_info=True,
            )
            return []

    def _configure_config_env(self, stack_name: str) -> str:
        """
        Point `idp_common` at this stack's configuration table, bucket and Region,
        for the current call only.

        The values are bound with `idp_common.deployment_env.bind`, a context
        variable, never written to `os.environ`. A process can hold several
        `IDPClient`s for different stacks or Regions (a notebook, the MCP server, a
        thread pool), and a process-wide variable written here was read by every
        other call in flight: one stack's save could land in the other stack's
        table, or cut its revision in the other stack's bucket. Every public method
        of the operation classes that call this runs inside
        `deployment_env.isolated()` (`idp_sdk._core.call_scope.isolated_calls`),
        so the binding ends when the call returns and the caller's context and
        environment are as they were.

        Table AND bucket, because revision history lives in two places: the
        counters and index in DynamoDB, the recorded configurations in S3 under the
        Configuration bucket. `ConfigRevisionStore` treats a missing bucket as
        "history disabled" and silently does nothing, so binding only the table
        meant every CLI/SDK save skipped cutting a revision. A stack with no
        bucket binds an empty one, so a bucket another stack left in the
        environment is not used for this one.

        The Region, because some readers are too deep in `idp_common` to be handed
        one: `bedrock.model_utils._load_model_limits_from_dynamodb`, on
        `config-upload`'s own validation path, builds a `ConfigurationManager`
        with no caller able to pass one, and `regional_models.stack_region` picks
        the Region's inference profile for every model key a configuration leaves
        out (`RegionalModelDefaults`). Both read the bound Region before the
        environment, so `config-download` from an EU stack resolves those keys for
        the EU even when the shell's `AWS_REGION` names another Region. So do
        `BedrockClient`, the discovery classes and the bootstrap's test-set upload
        (`synthesis.packet_io`) when they are given no Region. boto3's own Region
        resolution does not see the binding, so each of those passes it
        explicitly (`idp_common/config/README.md` lists them).

        The Region bound is `idp_sdk.resolve_region`'s answer: `--region` when
        given, otherwise the Region boto3's default session resolves, which is the
        one the lookup below (`_cloudformation_client`) reaches. When nothing
        resolves (or a test double stands in for boto3), no Region is bound and
        the environment's is read as before.

        Returns the configuration table's physical ID.
        """
        from idp_common import deployment_env

        region = self._resolved_region()

        found = self._lookup_stack_resources(
            stack_name, {"ConfigurationTable", "ConfigurationBucket"}
        )

        config_table = found.get("ConfigurationTable")
        if not config_table:
            raise IDPResourceNotFoundError(
                f"ConfigurationTable not found in stack '{stack_name}'"
            )

        config_bucket = found.get("ConfigurationBucket")
        if not config_bucket:
            logger.warning(
                f"Stack '{stack_name}' has no ConfigurationBucket; configuration "
                f"revision history is unavailable for this stack"
            )
        # Undone when the call ends: every public method that reaches here runs
        # inside `deployment_env.isolated()` (`isolated_calls`).
        deployment_env.bind(
            configuration_table=config_table,
            configuration_bucket=config_bucket,
            region=region or None,
        )

        return config_table

    @staticmethod
    def parse_features(
        features: "str | list[str] | tuple[str, ...]",
    ) -> "str | list[str]":
        """Read a ``features`` value as a feature-set name or a list of sections.

        A string is split on commas and blank segments are dropped, so a trailing
        or doubled comma is harmless. If exactly one name remains and it is a
        feature-set name (``min``, ``core``, ``all``), that is the preset; anything
        else is a list of section names, so a single name and a list are the same
        request. A list or tuple is taken as section names as given. Which names
        are sections is decided by ``generate_config_template``, which refuses an
        unknown one.

        Raises:
            IDPValidationError: The value names no section at all, or is neither
                a string nor a list of strings.
        """
        from idp_common.config.merge_utils import FEATURE_SETS

        if isinstance(features, (list, tuple)) and all(
            isinstance(name, str) for name in features
        ):
            return [name.strip() for name in features if name.strip()]
        if not isinstance(features, str):
            raise IDPValidationError(
                "features must be a feature-set name or section names, as a "
                f"comma-separated string or a list; got {type(features).__name__}."
            )
        names = [name.strip() for name in features.split(",") if name.strip()]
        if not names:
            raise IDPValidationError(
                "features contains no section names. Give a feature set "
                f"({', '.join(FEATURE_SETS)}) or one or more section names, "
                "comma-separated."
            )
        if len(names) == 1 and names[0] in FEATURE_SETS:
            return names[0]
        return names

    def create(
        self,
        features: "str | list[str]" = "min",
        pattern: str = "pattern-2",
        output: Optional[str] = None,
        include_prompts: bool = False,
        include_comments: bool = True,
        **kwargs,
    ) -> ConfigCreateResult:
        """Generate an IDP configuration template.

        Args:
            features: A feature set (``min``, ``core``, ``all``), or one or more
                section names, comma-separated or as a list (see
                ``parse_features``). ``all`` is every section except hitl, chat,
                rule_validation and routing. Uploaded, every setting the
                template writes resets the deployment's value to the default,
                so edit it first
            pattern: Pattern to use (pattern-1, pattern-2)
            output: Optional output file path
            include_prompts: Include prompt templates
            include_comments: Include explanatory comments
            **kwargs: Additional parameters

        Returns:
            ConfigCreateResult with generated configuration

        Raises:
            IDPValidationError: ``features`` names no section, an unknown feature
                set or section, or is not a string or list of strings, or names
                only sections that are empty in the system defaults (``classes``
                alone), or ``pattern`` is not a known pattern.
        """
        from idp_common.config.merge_utils import generate_config_template

        try:
            yaml_content = generate_config_template(
                features=self.parse_features(features),
                pattern=pattern,
                include_prompts=include_prompts,
                include_comments=include_comments,
            )
        except ValueError as e:
            raise IDPValidationError(str(e)) from e

        if output:
            with open(output, "w", encoding="utf-8") as f:
                f.write(yaml_content)

        return ConfigCreateResult(yaml_content=yaml_content, output_path=output)

    @staticmethod
    def _validation_unavailable(
        cause: ImportError, *, document_loaded: bool = False
    ) -> ConfigValidationResult:
        """The verdict for an installation that cannot run the checks at all.

        `valid` is False, because nothing about the configuration was established
        and a caller that gates on `valid` must keep refusing: `upload(validate=True)`
        is such a caller, and reporting True here would store an unchecked
        configuration. `validation_available` is what separates this from a
        configuration that was checked and found wrong — the distinction a caller
        needs and cannot get from `valid`, and one it should not have to read out of
        an error message.
        """
        return ConfigValidationResult(
            valid=False,
            validation_available=False,
            document_loaded=document_loaded,
            errors=[
                # "Validation" is load-bearing in this sentence: `idp-cli
                # config-upload` keys its `--no-validate` hint on the word, and that
                # hint is the useful one here — a component only the checks need can
                # be missing while everything the upload itself needs is present.
                f"Validation unavailable in this installation: {cause}. This "
                "environment is missing part of idp_common, which performs the "
                "checks."
            ],
        )

    def validate(
        self,
        config_file: str,
        pattern: Optional[str] = None,
        show_merged: bool = False,
        strict: bool = False,
        region: Optional[str] = None,
        stored_patterns: Optional[List[Any]] = None,
        **kwargs,
    ) -> ConfigValidationResult:
        """Validate a configuration file against system defaults.

        Args:
            config_file: Path to configuration file
            pattern: The system defaults to validate against (``pattern-1`` or
                ``pattern-2``). Defaults to the ones the file's own processing
                mode (``use_aws_blueprints``) selects, so a Blueprint-mode file is
                checked as the configuration it will run as (#2905).
            show_merged: Include merged configuration in result
            strict: If True, report deprecated/unknown fields as errors
                    (the caller decides whether to fail — the SDK only reports them)
            region: The Region of the stack the configuration is for. When given,
                    a model ID whose cross-Region inference-profile prefix that
                    Region cannot call (an ``eu.`` profile for ``us-east-1``) is an
                    error. Not taken from the client or the environment: validation
                    is offline and names no stack, so an ambient Region could be
                    another stack's. ``upload`` passes the Region it finds the
                    stack in.
            stored_patterns: The document name and page-content patterns the
                    target profile and the default profile already store. A
                    pattern one of them holds on the same entry is not an error,
                    as saving the profile does not refuse it. ``upload`` reads
                    them from the stack; without them every pattern in the file
                    is checked for length and for compiling.
            **kwargs: Additional parameters

        Returns:
            ConfigValidationResult with validation status, including deprecated_fields
            and unknown_fields populated when extra keys are found. An installation
            that cannot run the checks at all is reported the same way — as a result
            with `validation_available` False and the missing component named in
            `errors` — rather than as an exception out of a method whose contract is
            to return a verdict.
        """

        # `idp_common` does the checking, and a method whose contract is to return a
        # verdict has to answer when it is not importable rather than raise out of a
        # `from` statement. `idp_common` is an unconditional requirement of this
        # package, so an install that resolved cannot be missing it — what this
        # covers is an environment assembled by other means, which is the ordinary
        # case for the Lambda packages here (a handler tree plus a pruned copy of the
        # library, sized against the deployment limit) and for anything vendoring a
        # subset. `examples/lambda_function.py` calls this method from a handler and
        # serialises the result.
        #
        # Both frames below can raise, and which one does depends on WHICH part is
        # missing rather than on how much: the import fails for anything
        # `idp_common.config`'s own `__init__` pulls in — `models` included, since it
        # imports it — while the modules the validation stack alone imports, and
        # imports lazily (`bedrock.prompt_cache`, `config.migrations`,
        # `config.hook_reachability`, `schema.multi_instance`), surface out of
        # `validate_config` on the second. Both are caught by ImportError's TYPE
        # rather than by module name or message text: the spellings differ per
        # module and per cause, and a rule written against any of them misses the
        # rest.
        try:
            from idp_common.config.merge_utils import (
                pattern_for_config,
                validate_config,
            )
        except ImportError as e:
            # Before the file is opened, so nothing is known about it either.
            return ConfigOperation._validation_unavailable(e, document_loaded=False)

        try:
            user_config = ConfigOperation._load_config_file(config_file)
        except IDPValidationError as e:
            return ConfigValidationResult(
                valid=False, document_loaded=False, errors=[str(e)]
            )

        if not pattern:
            pattern = pattern_for_config(
                user_config if isinstance(user_config, dict) else {}
            )
        try:
            result = validate_config(
                user_config,
                pattern=pattern,
                region=region,
                stored_patterns=stored_patterns or (),
            )
        except ImportError as e:
            return ConfigOperation._validation_unavailable(e, document_loaded=True)

        # Keys the configuration models will not read, at every depth, as found by
        # validate_config. Computing `set(config) - set(IDPConfig.model_fields)` here
        # instead — which this did — reports every key IDPConfig does not declare, so
        # it named two the loader honours: `description`, which update_configuration
        # pops and stores, and `rule_classes`, which is renamed to `policy_classes`.
        # It also saw only the top level, where a typo is least likely. The warnings
        # already carry these findings in prose, with the path and, where there is
        # one, the field the key was meant to be.
        errors = list(result.get("errors", []))
        warnings = list(result.get("warnings", []))
        ignored = result.get("ignored_keys", [])
        deprecated_fields = sorted(
            f["path"] for f in ignored if f["kind"] == "deprecated"
        )
        unknown_fields = sorted(f["path"] for f in ignored if f["kind"] == "unknown")

        return ConfigValidationResult(
            valid=result["valid"],
            errors=errors,
            warnings=warnings,
            deprecated_fields=deprecated_fields,
            unknown_fields=unknown_fields,
            merged_config=result.get("merged_config") if show_merged else None,
            class_count=ConfigOperation._class_count(user_config),
        )

    @staticmethod
    def _load_config_file(config_file: str) -> Any:
        """Read ``config_file`` as YAML, the way ``validate`` and ``migrate`` both do.

        Raises:
            IDPValidationError: The file is not valid YAML ("YAML syntax error: ...")
                or could not be read at all ("Failed to load file: ...") — two
                problems with different remedies, so the message says which.
        """
        from pathlib import Path

        import yaml

        from idp_common.config.merge_utils import load_yaml_file

        try:
            return load_yaml_file(Path(config_file))
        except yaml.YAMLError as e:
            raise IDPValidationError(f"YAML syntax error: {e}") from e
        except Exception as e:
            raise IDPValidationError(f"Failed to load file: {e}") from e

    @staticmethod
    def _class_count(user_config: Any) -> Optional[int]:
        """How many document classes the file itself defines (None: not a mapping)."""
        if not isinstance(user_config, dict):
            return None
        classes = user_config.get("classes")
        return len(classes) if isinstance(classes, list) else 0

    def routing_to_dmn(
        self, config: Any, dmn_version: str = "1.5", table_id: Optional[str] = None
    ) -> str:
        """Write one routing table of a configuration as DMN XML.

        The conversion is local: it reads no stack and calls no AWS service. The
        DMN file holds the routing table (its rules, conditions and outcomes) and
        can be opened in a DMN editor; ``routing_from_dmn`` reads it back.

        Args:
            config: A configuration as a dict, or the path of a YAML or JSON
                configuration file. Its ``routing`` section is converted; a dict
                that is a routing section itself (it has ``tables``) is accepted
                too
            dmn_version: The DMN version to write: "1.5" or "1.3"
            table_id: The table to write; by default the Review Routing step's

        Returns:
            The DMN XML

        Raises:
            IDPValidationError: the configuration has no routing section, or the
                section cannot be written as a DMN decision table
        """
        from pydantic import ValidationError

        from idp_common.config.routing_models import RoutingConfig
        from idp_common.decision_tables.models import DecisionTableError
        from idp_common.review_queues import routing_dmn

        if isinstance(config, str):
            config = self._load_config_file(config)
        if not isinstance(config, dict):
            raise IDPValidationError(
                "The configuration must be a mapping with a routing section"
            )
        section = config.get("routing") if "routing" in config else config
        if not isinstance(section, dict) or "tables" not in section:
            raise IDPValidationError("The configuration has no routing section")
        try:
            routing = RoutingConfig.model_validate(section)
            return routing_dmn.export_xml(
                routing, dmn_version=dmn_version, table_id=table_id
            )
        except ValidationError as e:
            raise IDPValidationError(
                f"The routing section is not valid: {e.error_count()} problem(s), "
                f"the first at "
                f"{'.'.join(str(part) for part in e.errors()[0]['loc']) or 'the top'}"
            ) from e
        except DecisionTableError as e:
            raise IDPValidationError(
                f"The routing section cannot be written: {e}"
            ) from e

    def routing_from_dmn(
        self, xml: Any, table_id: Optional[str] = None, into: Any = None
    ) -> dict:
        """Read a DMN decision table as a routing section.

        The conversion is local: it reads no stack and calls no AWS service, so
        the queues the rules name are not checked here. They are checked when a
        configuration that holds the section is uploaded to a stack.

        Args:
            xml: The DMN XML, as text or bytes
            table_id: The id the table gets; by default the id the file carries,
                which is the Review Routing table's for a file exported from it
            into: A configuration (a dict, or the path of a YAML or JSON file)
                whose routing section the table goes into: it replaces the table
                with its id, or is added, and the other tables are kept. An
                upload replaces a profile's whole routing section, so pass the
                profile's configuration here to keep its other tables

        Returns:
            ``{"routing": {...}}``: the section under its configuration key, ready
            to be merged into a configuration or written to a file and uploaded

        Raises:
            IDPValidationError: the XML is not a decision table this product can
                read, or ``into`` has no readable routing section. The message
                names what is wrong
        """
        from pydantic import ValidationError

        from idp_common.config.routing_models import RoutingConfig
        from idp_common.decision_tables.models import DecisionTableError
        from idp_common.review_queues import routing_dmn

        if not isinstance(xml, (str, bytes)) or not xml.strip():
            raise IDPValidationError("The DMN XML is empty")
        try:
            routing = routing_dmn.import_xml(xml, table_id=table_id)
        except DecisionTableError as e:
            raise IDPValidationError(f"The DMN file cannot be read: {e}") from e
        if into is not None:
            if isinstance(into, str):
                into = self._load_config_file(into)
            section = into.get("routing") if isinstance(into, dict) else None
            if not isinstance(section, dict):
                raise IDPValidationError(
                    "The configuration to put the table into has no routing section"
                )
            try:
                base = RoutingConfig.model_validate(section)
            except ValidationError as e:
                raise IDPValidationError(
                    f"The routing section to put the table into is not valid: "
                    f"{e.error_count()} problem(s)"
                ) from e
            routing = routing_dmn.with_table(base, routing.tables[0])
        return {"routing": routing.model_dump()}

    @staticmethod
    def _has_routing(user_config: Any) -> bool:
        return isinstance(user_config, dict) and "routing" in user_config

    def _routing_queue_lookup(self, resources: Dict[str, str], user_config: Any):
        """A lookup of the stack's production review queues, for an upload.

        Routing rules name review queues by id, and a rule that names a queue the
        stack does not have is refused when it is saved. The lookup is built only
        for a configuration that has a routing section. A stack with no review
        queues table answers None: queue ids are then checked for their form.
        """
        if not self._has_routing(user_config):
            return None
        table = resources.get("HITLTable")
        if not table:
            return None
        from idp_common.review_queues.queue_defs import production_queue_lookup
        from idp_common.review_queues.store import ReviewStore

        store = ReviewStore(table, region=self._resolved_region())
        return production_queue_lookup(store.queue_defs)

    def _routing_engines(
        self, stack_name: str, resources: Dict[str, str], user_config: Any
    ):
        """The engines the stack can run, for an upload with a routing section.

        A stack with no DMN engine (a headless one, or one deployed before the
        engine existed) has no ``DmnEngineFunctionArn`` output and runs only
        ``builtin``, so a table at a hook stage that names ``kie`` is refused
        rather than saved to stop every document. ``None`` (no check) for a stack
        that has the engine, for one whose outputs cannot be read, or for an upload
        with no routing section. ``resources`` has no ``DmnEngineFunction`` key for
        a host resolved through its Parameter Store contract, and the stack's
        outputs are asked then.
        """
        if not self._has_routing(user_config):
            return None
        engine = resources.get("DmnEngineFunction")
        if engine is None:
            from idp_sdk._core.stack_info import StackInfo

            engine = StackInfo(
                stack_name, self._resolved_region()
            ).dmn_engine_function()
        if engine is None or engine:
            return None
        from idp_common.decision_tables.engine import BUILTIN

        return (BUILTIN,)

    def migrate(
        self,
        config_file: str,
        output: Optional[str] = None,
        **kwargs,
    ) -> ConfigMigrateResult:
        """Migrate a configuration file to the current configuration format.

        The file is converted the way the loader converts it (for example, v0.5
        to v0.6 field layouts) and returned as YAML headed by a comment naming the
        format version and the source file, so the result can be saved and
        imported without being converted again. Nothing is validated; use
        ``validate`` for that.

        Args:
            config_file: Path to the configuration file
            output: Optional path to write the migrated YAML to
            **kwargs: Additional parameters

        Returns:
            ConfigMigrateResult with the migrated YAML and the format version

        Raises:
            IDPValidationError: The file is not valid YAML, could not be read, or
                its top level is not a mapping.
        """
        import yaml

        from idp_common.config.migrations import migrate_config

        user_config = self._load_config_file(config_file)
        if not isinstance(user_config, dict):
            # The loader and validate() refuse this too; migrate_config would raise
            # an AttributeError from deep inside it.
            raise IDPValidationError(
                "The configuration's top level must be a mapping of section names "
                f"to settings; this file holds a {type(user_config).__name__}."
            )
        migrated = migrate_config(user_config)
        version = migrated.get("config_format_version")
        yaml_content = (
            f"# Migrated to config_format_version {version or '?'} "
            f"from: {config_file}\n\n"
        ) + yaml.dump(
            migrated,
            default_flow_style=False,
            sort_keys=False,
            allow_unicode=True,
            width=120,
        )
        if output:
            with open(output, "w", encoding="utf-8") as f:
                f.write(yaml_content)
        return ConfigMigrateResult(
            yaml_content=yaml_content,
            config_format_version=None if version is None else str(version),
            output_path=output,
        )

    def download(
        self,
        stack_name: Optional[str] = None,
        output: Optional[str] = None,
        format: str = "full",
        pattern: Optional[str] = None,
        config_version: Optional[str] = None,
        config_revision: Optional[int] = None,
        *,
        config_profile: Optional[str] = None,
        **kwargs,
    ) -> ConfigDownloadResult:
        """Download configuration from a deployed IDP stack.

        Args:
            stack_name: Optional stack name override
            output: Optional output file path
            format: Format type ('full' or 'minimal')
            pattern: Pattern override
            config_version: Configuration profile to download (default: active version)
            config_revision: Download an exact revision of that profile rather than
                its current configuration — how you retrieve what an earlier run
                actually used, or branch a new iteration from an older one.
            config_profile: Configuration profile (the current name for
                config_version; either may be given, not both with different values).
            **kwargs: Additional parameters

        Returns:
            ConfigDownloadResult with downloaded configuration

        Raises:
            IDPResourceNotFoundError: If the named profile does not exist, or if the
                requested revision is not retained. Answering anything else would
                hand back a *different* configuration than the one asked for, under
                the same filename — and for a missing profile the answer on offer was
                the YAML null document, which every downstream reader takes for an
                empty configuration.
        """
        config_version = resolve_config_profile(config_profile, config_version)

        import yaml

        name = self._client._require_stack(stack_name)
        config_table = self._configure_config_env(name)

        # If no version specified, resolve the active version from DynamoDB
        # (all configs are stored as Config#<version>, never as bare "Config")
        if not config_version:
            from idp_common.config.configuration_manager import ConfigurationManager

            manager = ConfigurationManager(region=self._client._region)
            for v in manager.list_config_versions():
                if v.get("isActive"):
                    config_version = v.get("versionName")
                    logger.info(f"Resolved active config version: {config_version}")
                    break
            if not config_version:
                from idp_common.config.constants import DEFAULT_VERSION

                config_version = DEFAULT_VERSION
                logger.info(
                    f"No active version found, falling back to: {config_version}"
                )

        if config_revision is not None:
            from idp_common.config.configuration_manager import ConfigurationManager

            manager = ConfigurationManager(region=self._client._region)
            body = manager.get_revision(config_version, int(config_revision))
            if body is None:
                raise IDPResourceNotFoundError(
                    f"Revision r{config_revision} of configuration profile "
                    f"'{config_version}' is not available (deleted, pruned, or the "
                    f"stack has no revision history)"
                )
            # Strip the storage-format marker and the discriminator; neither is
            # part of the configuration a caller edits or re-uploads.
            config_data = {
                k: v
                for k, v in body.items()
                if k not in ("_config_format", "config_type")
            }
        else:
            from idp_common.config import ConfigurationReader

            reader = ConfigurationReader(
                table_name=config_table, region=self._client._region
            )
            # `as_dict=True` is the declared way to ask for the dict form. The
            # implementation also takes an undeclared `as_model`, but it only has
            # an effect when True, so `as_model=False` asked for nothing.
            config_data = reader.get_configuration(
                "Config", version=config_version, as_dict=True
            )
            if config_data is None:
                # `get_configuration` answers `None` for a profile that does not
                # exist, and this branch used to pass that straight on:
                # `yaml.dump(None)` is the string "null\n...\n", so
                # `config-download --config-profile lendnig > config.yaml` exited 0
                # and left a file every downstream step reads as an *empty*
                # configuration (#1230). The revision branch above raises for exactly
                # this case; the two paths disagreed.
                raise IDPResourceNotFoundError(
                    f"Configuration profile '{config_version}' does not exist on "
                    f"stack '{name}'. Run `idp-cli config-list` to see the profiles "
                    f"that do."
                )

        if format == "minimal":
            # The minimal form is computed in idp_common: it picks the defaults the
            # configuration's processing mode selects (`use_aws_blueprints`,
            # formerly `use_bda`) unless `pattern` names them, and it always keeps
            # the keys that select those defaults, so the file uploads back to the
            # same mode (#2905).
            from idp_common.config.merge_utils import get_minimal_config

            config_data = get_minimal_config(config_data, pattern=pattern)

        yaml_content = yaml.dump(
            config_data,
            default_flow_style=False,
            sort_keys=False,
            allow_unicode=True,
            width=120,
        )

        if output:
            with open(output, "w", encoding="utf-8") as f:
                f.write(f"# Configuration downloaded from stack: {name}\n")
                f.write(f"# Format: {format}\n")
                if config_revision is not None:
                    # Provenance in the file itself: a downloaded revision and a
                    # downloaded head are otherwise indistinguishable on disk.
                    f.write(
                        f"# Profile: {config_version} (revision r{config_revision})\n"
                    )
                f.write("\n")
                f.write(yaml_content)

        return ConfigDownloadResult(
            config=config_data or {},
            yaml_content=yaml_content,
            output_path=output,
            revision=int(config_revision) if config_revision is not None else None,
        )

    @staticmethod
    def _mode_switch_warning(
        config_version: Optional[str], existing: Any, user_config: Any
    ) -> Optional[str]:
        """A warning when an upload switches an existing profile's processing mode.

        A minimal download always states `use_aws_blueprints` (#2905), so a
        Pipeline-mode file uploaded over a Blueprint-mode profile switches it to
        Pipeline mode. That is what the file says, so it is not refused, but the
        switch is reported. A file that does not state the mode changes nothing.
        """
        from idp_common.config.flags import blueprint_mode_value, flag_is_true

        if not isinstance(user_config, dict) or not (
            "use_aws_blueprints" in user_config or "use_bda" in user_config
        ):
            return None
        before = flag_is_true(blueprint_mode_value(existing))
        after = flag_is_true(blueprint_mode_value(user_config))
        if before == after:
            return None
        names = {True: "Blueprint mode", False: "Pipeline mode"}
        return (
            f"This upload switches profile '{config_version}' from {names[before]} "
            f"to {names[after]}: the file sets use_aws_blueprints: "
            f"{str(after).lower()}. Remove the key from the file to keep the "
            "profile's mode."
        )

    def upload(
        self,
        config_file: str,
        config_version: Optional[str] = None,
        stack_name: Optional[str] = None,
        validate: bool = True,
        pattern: Optional[str] = None,
        description: Optional[str] = None,
        *,
        config_profile: Optional[str] = None,
        created_by: Optional[str] = None,
        revision_notes: Optional[str] = None,
        **kwargs,
    ) -> ConfigUploadResult:
        """Upload a configuration file to a deployed IDP stack.

        Args:
            config_file: Path to configuration file
            config_version: Configuration profile to upload to (e.g., "default", "v1", "v2").
                Use "default" to update the base default configuration.
                If the profile doesn't exist it is created, from the `default`
                profile with the file applied over it. Only a read that
                succeeds and finds nothing counts as "doesn't exist": any other
                read failure refuses the upload with `success=False` and writes
                nothing (#2930).
            config_profile: Configuration profile (the current name for
                config_version; either may be given, not both with different values).
            stack_name: Optional stack name override
            validate: Validate before uploading
            pattern: Pattern for validation; defaults to the one the file's own
                processing mode selects
            description: Description for the configuration version
            revision_notes: What this upload changed, recorded on the revision and
                shown as "Notes" in the revision history — e.g. "raised topK to 20".
                Distinct from `description`, which sets the PROFILE's description and
                is overwritten by every save; this is per-revision and immutable.
                Without it a profile edited programmatically has a history of
                timestamps with no statement of intent.
            created_by: Recorded as the author of the revision this save cuts, and
                shown as "By" in the revision history. The API path derives it from
                the caller's Cognito identity; an SDK caller has no such identity,
                so it defaults to "system" — set it to something that identifies
                your automation if you want its saves attributable.
            **kwargs: Additional parameters

        Returns:
            ConfigUploadResult with upload status. Its ``warnings`` list what the
            saved configuration will not do although the upload succeeded, for
            example a routing rule that tests a policy rule result while policy
            rule validation is off for the profile.
        """
        config_version = resolve_config_profile(
            config_profile, config_version, required=True
        )
        import json

        import yaml

        name = self._client._require_stack(stack_name)

        try:
            with open(config_file, "r", encoding="utf-8") as f:
                content = f.read()

            if config_file.endswith(".json"):
                user_config = json.loads(content)
            else:
                user_config = yaml.safe_load(content)
        except Exception as e:
            return ConfigUploadResult(
                success=False, error=f"Failed to load config: {e}"
            )

        # Check if config has managed=true and reject it
        if isinstance(user_config, dict) and user_config.get("managed") is True:
            return ConfigUploadResult(
                success=False,
                error="Cannot upload managed configuration via CLI. Managed configs are stack-controlled and overwritten on stack updates. Remove 'managed: true' from your config or set 'managed: false'.",
            )

        # Ensure managed field is explicitly set to false for user-uploaded configs.
        # Force-write this field even if absent to protect against future model defaults
        # changing — if the ConfigurationManager later defaults managed to true,
        # user-uploaded configs would be incorrectly marked as stack-managed and
        # overwritten on stack updates.
        if isinstance(user_config, dict):
            user_config["managed"] = False

        # The validation warnings travel with every result from here on, success or
        # not. `validate` already computes them (unread keys with the field they were
        # meant to be, prompt-cache and fallback-class findings, ...), and before they
        # were carried here they were dropped on this path: `config-upload` printed
        # none of them, so a finding added to validate_config reached only callers of
        # `config-validate`, never the command that stores the configuration.
        validation_warnings: list[str] = []
        if validate:
            from idp_sdk._core.region import resolve_region

            # The Region the stack is looked up in (see _configure_config_env), so
            # a model ID that Region cannot call is refused before it is stored.
            # With no `pattern`, `validate` checks the file against the defaults
            # its own processing mode selects, as `config-validate` does (#2905).
            result = self.validate(
                config_file,
                pattern=pattern,
                region=resolve_region(self._client._region),
                stored_patterns=self._stored_patterns(
                    name, config_version, user_config
                ),
            )
            validation_warnings = list(result.warnings)
            if not result.valid:
                # The gate holds either way — an unchecked configuration is not
                # stored — but the two refusals ask for different things from the
                # operator: one is a file to fix, the other is a component to
                # install. Saying "validation failed" for the second sends them
                # looking through a configuration that may be perfectly good.
                reason = (
                    "Validation failed"
                    if result.validation_available
                    else "Validation unavailable"
                )
                return ConfigUploadResult(
                    success=False,
                    error=f"{reason}: {'; '.join(result.errors)}",
                    warnings=validation_warnings,
                )

        self._configure_config_env(name)

        try:
            from idp_common.config.configuration_manager import ConfigurationManager

            # `region=` is not optional decoration. _configure_config_env above
            # resolved the ConfigurationTable NAME from CloudFormation in
            # self._client._region, and a DynamoDB table name is not
            # region-qualified — so a manager built without the region reads and
            # writes that name in whatever region the ambient credentials resolve
            # to. On a multi-region account that is a successful write to another
            # stack's configuration table, reported as success. Every
            # ConfigurationManager in this module is constructed the same way for
            # the same reason.
            manager = ConfigurationManager(region=self._client._region)

            # Check whether the profile already exists and set saveAsVersion for a
            # new one. A new profile is built from the default profile with the
            # file applied over it, so only a read that succeeds and finds nothing
            # may mean "new". Any other failure (throttling, a network error, a
            # stored record that does not load) leaves the question open, and
            # answering it with "new" would replace an existing profile's
            # settings with the default profile's, reported as success (#2930).
            version_exists = False
            version_created = False
            existing = None
            if config_version:
                try:
                    existing = manager.get_configuration(
                        "Config", version=config_version
                    )
                except Exception as e:  # noqa: BLE001 - any failure refuses
                    logger.warning(
                        f"Refusing upload to configuration profile "
                        f"'{config_version}': could not read it: {e}",
                        exc_info=True,
                    )
                    from idp_common.config.constants import DEFAULT_VERSION

                    # Every new profile is built from `default`, so a new name
                    # is a way round an unreadable profile only when that
                    # profile is not `default` itself.
                    remedy = (
                        "the default profile has to be repaired, because every "
                        "new profile is built from it."
                        if config_version == DEFAULT_VERSION
                        else "upload the file under a different profile name, "
                        "which creates it from the default profile with the "
                        "file applied over it, not from the profile that would "
                        "not load."
                    )
                    return ConfigUploadResult(
                        success=False,
                        error=(
                            f"Could not read configuration profile "
                            f"'{config_version}' to tell whether it already "
                            f"exists, so nothing was uploaded: {e}. Retry the "
                            "upload. If the error persists, the stored profile "
                            f"itself may not load: {remedy}"
                        ),
                        warnings=validation_warnings,
                    )
                version_exists = existing is not None

                if not version_exists:
                    # New version — signal ConfigurationManager to create a new version record
                    user_config["saveAsVersion"] = True
                    version_created = True

            config_json = json.dumps(user_config)
            # What the saved configuration will not do although the save is
            # accepted: the manager adds to this list and still returns a bool.
            warnings: list[str] = []
            if version_exists:
                mode_switch = self._mode_switch_warning(
                    config_version, existing, user_config
                )
                if mode_switch:
                    warnings.append(mode_switch)
            # The stack is read once, and only for a routing section to check.
            resources = (
                self._client._get_stack_resources(name)
                if self._has_routing(user_config)
                else {}
            )
            success = manager.handle_update_custom_configuration(
                config_json,
                version=config_version,
                description=description,
                created_by=created_by,
                revision_notes=revision_notes,
                routing_queue_lookup=self._routing_queue_lookup(resources, user_config),
                routing_engines=self._routing_engines(name, resources, user_config),
                warnings=warnings,
            )

            # Report the revision this upload produced. Without it a caller can
            # upload iteration N and then have no way to pin the run to exactly
            # what it just uploaded — it would have to guess a number, or name a
            # whole new profile per iteration (which is what the Auto Optimizer
            # extension does today). Reading the published counter rather than
            # threading a return value through handle_update_custom_configuration
            # also gets the no-op case right: a save that changed nothing cuts no
            # new revision, and the correct answer is the revision already current.
            revision = None
            if success and config_version:
                try:
                    revision = manager.resolve_published_revision(config_version)
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        f"Uploaded '{config_version}' but could not read its "
                        f"revision number: {e}"
                    )

            return ConfigUploadResult(
                success=success,
                version=config_version,
                version_created=version_created,
                revision=revision,
                error=None if success else "Upload failed",
                # What validation found, then what the save accepted and will not do.
                warnings=[*validation_warnings, *warnings],
            )
        except Exception as e:
            return ConfigUploadResult(
                success=False, error=str(e), warnings=validation_warnings
            )

    def list(
        self,
        stack_name: Optional[str] = None,
        **kwargs,
    ) -> ConfigListResult:
        """List all configuration versions in a deployed IDP stack.

        Args:
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            ConfigListResult with typed list of configuration versions
        """

        name = self._client._require_stack(stack_name)
        self._configure_config_env(name)

        try:
            from idp_common.config.configuration_manager import ConfigurationManager

            manager = ConfigurationManager(region=self._client._region)
            versions_raw = manager.list_config_versions()

            versions = [
                ConfigVersionInfo(
                    version_name=v.get("versionName", v.get("version_name", str(v)))
                    if isinstance(v, dict)
                    else str(v),
                    # `bool(... or False)` rather than `.get(key, False)`: a profile
                    # record written without an IsActive attribute comes back with
                    # the key PRESENT and the value None, so the default never
                    # applied and pydantic rejected None — which took the whole
                    # command down for every profile, not just that one. Found by
                    # running config-list against a live stack.
                    is_active=bool(v.get("isActive") or v.get("is_active") or False)
                    if isinstance(v, dict)
                    else False,
                    created_at=v.get("createdAt", v.get("created_at"))
                    if isinstance(v, dict)
                    else None,
                    updated_at=v.get("updatedAt", v.get("updated_at"))
                    if isinstance(v, dict)
                    else None,
                    description=v.get("description") if isinstance(v, dict) else None,
                    managed=bool(v.get("managed") or False)
                    if isinstance(v, dict)
                    else False,
                    latest_revision=v.get("latestRevision")
                    if isinstance(v, dict)
                    else None,
                    published_revision=v.get("publishedRevision")
                    if isinstance(v, dict)
                    else None,
                )
                for v in (versions_raw or [])
            ]

            return ConfigListResult(versions=versions, count=len(versions))
        except Exception as e:
            raise IDPResourceNotFoundError(f"Failed to list configurations: {e}") from e

    def revisions(
        self,
        config_version: Optional[str] = None,
        stack_name: Optional[str] = None,
        *,
        config_profile: Optional[str] = None,
        **kwargs,
    ) -> ConfigRevisionListResult:
        """Revision history of one Configuration Profile, newest first.

        Every save of a profile cuts an immutable revision. This lists the ones
        still retained (the last 20, plus anything labeled, pinned by a test run,
        or currently in use), so a caller can see its own iterations, fetch an
        earlier one with `download(config_revision=...)`, or pin one for
        processing with `config_revision=` on `batch.process`.

        Args:
            config_version: Configuration profile whose history to list
            config_profile: Configuration profile (the current name for
                config_version; either may be given, not both with different values).
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            ConfigRevisionListResult with the retained revisions, newest first.
            An empty list means no history — an older deployment, or a profile
            untouched since the stack was upgraded.
        """
        config_version = resolve_config_profile(
            config_profile, config_version, required=True
        )

        name = self._client._require_stack(stack_name)
        self._configure_config_env(name)

        try:
            from idp_common.config.configuration_manager import ConfigurationManager

            manager = ConfigurationManager(region=self._client._region)
            # A disabled store returns [] from every read, which would report
            # "this profile has no history" for a profile that has plenty — the
            # store just cannot see it. Say which of the two it is.
            if not manager.revisions.enabled:
                raise IDPProcessingError(
                    f"Configuration revision history is unavailable for stack "
                    f"'{name}' (no Configuration bucket resolved), so the history "
                    f"of profile '{config_version}' cannot be read. This is not the "
                    f"same as the profile having no revisions."
                )
            entries = manager.list_revisions(config_version)
        except IDPProcessingError:
            raise
        except Exception as e:
            raise IDPResourceNotFoundError(
                f"Failed to list revisions of configuration profile "
                f"'{config_version}': {e}"
            ) from e

        revisions = [
            ConfigRevisionInfo(
                revision=int(entry["revision"]),
                created_at=entry.get("createdAt"),
                created_by=entry.get("createdBy"),
                label=entry.get("label"),
                notes=entry.get("notes"),
                size_bytes=entry.get("sizeBytes"),
                published=bool(entry.get("published", False)),
                pinned=bool(entry.get("pinned", False)),
                class_fingerprint=entry.get("classFingerprint"),
            )
            for entry in (entries or [])
            if entry.get("revision") is not None
        ]
        return ConfigRevisionListResult(
            profile=config_version, revisions=revisions, count=len(revisions)
        )

    def activate(
        self,
        config_version: Optional[str] = None,
        stack_name: Optional[str] = None,
        *,
        config_profile: Optional[str] = None,
        **kwargs,
    ) -> ConfigActivateResult:
        """Activate a configuration version in a deployed IDP stack.

        If the configuration has use_aws_blueprints=True, performs BDA blueprint sync
        before activation (matches CLI and Web UI behavior).

        Args:
            config_version: Configuration profile to activate
            config_profile: Configuration profile (the current name for
                config_version; either may be given, not both with different values).
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            ConfigActivateResult with typed activation status and BDA sync details
        """
        config_version = resolve_config_profile(
            config_profile, config_version, required=True
        )

        name = self._client._require_stack(stack_name)
        self._configure_config_env(name)

        # Bound here, before the try, rather than beside the other BDA locals inside
        # it: the handler of last resort below has to be able to name it, and a local
        # first assigned inside the try is unbound for every exception raised before
        # that point — a `NameError` from inside an exception handler replaces the error
        # the caller actually needs to see.
        bda_service = None
        bda_orphaned_arns: list = []
        bda_classes_synced = 0
        bda_classes_failed = 0
        bda_unsent_classes: list = []

        try:
            from idp_common.config.configuration_manager import ConfigurationManager

            manager = ConfigurationManager(region=self._client._region)

            # Check if the version exists
            existing_config = manager.get_configuration(
                "Config", version=config_version
            )
            if not existing_config:
                return ConfigActivateResult(
                    success=False,
                    activated_version=config_version,
                    error=f"Configuration version '{config_version}' does not exist",
                )

            # Enhancement 2: BDA blueprint sync before activation
            from idp_common.config.flags import blueprint_mode_value, flag_is_true

            use_bda = flag_is_true(blueprint_mode_value(existing_config))

            bda_synced = False
            # `bda_classes_synced`, `bda_classes_failed`, `bda_orphaned_arns` and
            # `bda_service` are bound before the try above. The orphan list holds
            # blueprints the sync took out of the project but could not delete: they
            # belong to no class, so they are absent from the per-class status list and
            # do not count as a class failure, and they are reported so that a caller
            # told the activation succeeded — or that it failed — also learns that
            # cleanup is outstanding.

            if use_bda:
                logger.info(
                    "Configuration '%s' uses BDA — performing blueprint sync before activation",
                    config_version,
                )
                try:
                    from idp_common.blueprints.backend import linked_project_for_sync
                    from idp_common.blueprints.service import (
                        BlueprintService,
                        classes_not_sent,
                    )

                    bda_project_arn, bda_backend = linked_project_for_sync(
                        manager, config_version
                    )
                    bda_service = BlueprintService(
                        dataAutomationProjectArn=bda_project_arn,
                        region=self._client._region,
                        backend=bda_backend,
                        # Passed, never exported: STACK_NAME in os.environ would
                        # outlive this call and name this stack in the next one.
                        stack_name=name,
                    )

                    if not bda_project_arn:
                        bda_project_arn = bda_service.get_or_create_project_for_version(
                            config_version
                        )
                        bda_service.dataAutomationProjectArn = bda_project_arn

                    sync_result = (
                        bda_service.create_blueprints_from_custom_configuration(
                            sync_direction="idp_to_bda",
                            version=config_version,
                            sync_mode="replace",
                        )
                    )

                    sync_failed = [
                        item for item in sync_result if item.get("status") != "success"
                    ]
                    # A class not sent to BDA (no field a blueprint can hold) is
                    # a success but has no blueprint, so it is counted apart.
                    bda_unsent_classes = classes_not_sent(sync_result)
                    sync_succeeded = [
                        item
                        for item in sync_result
                        if item.get("status") == "success"
                        and not classes_not_sent([item])
                    ]

                    bda_classes_synced = len(sync_succeeded)
                    bda_classes_failed = len(sync_failed)
                    bda_orphaned_arns = list(bda_service.orphaned_blueprint_arns)
                    if bda_orphaned_arns:
                        logger.error(
                            "BDA sync left %d orphaned blueprint(s) in the account; "
                            "when this stack created the profile's project, run the "
                            "orphaned-blueprint cleanup to remove them: %s",
                            len(bda_orphaned_arns),
                            bda_orphaned_arns,
                        )

                    if bda_classes_synced == 0 and bda_classes_failed > 0:
                        # Total failure — abort activation. The orphan list is carried
                        # here too: the deletes run whatever happened to the classes,
                        # so this is the outcome most likely to have left one, and it
                        # is also the one where nothing else in the result mentions it.
                        return ConfigActivateResult(
                            success=False,
                            activated_version=config_version,
                            bda_synced=False,
                            bda_classes_synced=0,
                            bda_classes_failed=bda_classes_failed,
                            bda_orphaned_blueprint_arns=bda_orphaned_arns,
                            bda_unsent_classes=bda_unsent_classes,
                            error="BDA sync failed for all classes — activation aborted",
                        )
                    elif bda_classes_failed > 0:
                        # Partial failure — continue with partial sync (matching CLI behavior)
                        manager.set_bda_project_arn(
                            config_version, bda_project_arn, "partial"
                        )
                        logger.warning(
                            "BDA sync partially failed: %d succeeded, %d failed — continuing with activation",
                            bda_classes_synced,
                            bda_classes_failed,
                        )
                    else:
                        # Full success
                        manager.set_bda_project_arn(
                            config_version, bda_project_arn, "synced"
                        )

                    bda_synced = True

                except Exception as bda_exc:
                    logger.error("BDA blueprint sync raised an exception: %s", bda_exc)
                    # Read the orphans off the service rather than trusting the local:
                    # the deletes happen before the last two steps of a sync, both of
                    # which can raise, so a sync that never returned may still have
                    # left one — and in that case the local is untouched.
                    if bda_service is not None:
                        bda_orphaned_arns = list(bda_service.orphaned_blueprint_arns)
                    return ConfigActivateResult(
                        success=False,
                        activated_version=config_version,
                        bda_synced=False,
                        bda_classes_synced=bda_classes_synced,
                        bda_classes_failed=bda_classes_failed,
                        bda_orphaned_blueprint_arns=bda_orphaned_arns,
                        error=f"BDA sync error: {bda_exc}",
                    )

            # Activate the version (BDA sync complete, or use_bda is False)
            manager.activate_version(config_version)

            return ConfigActivateResult(
                success=True,
                activated_version=config_version,
                bda_synced=bda_synced,
                bda_classes_synced=bda_classes_synced,
                bda_classes_failed=bda_classes_failed,
                bda_orphaned_blueprint_arns=bda_orphaned_arns,
                bda_unsent_classes=bda_unsent_classes,
            )

        except IDPResourceNotFoundError:
            raise
        except IDPProcessingError:
            raise
        except Exception as e:
            # `manager.activate_version()` is outside the inner BDA handler, so a
            # throttle or a denial on that write lands here — after a sync that may
            # already have left a blueprint orphaned. Read the orphans off the service
            # for the same reason the inner handler does, and carry the class counts
            # too: a result that reports 0 synced and 0 failed after a sync that ran is
            # a third wrong answer.
            if bda_service is not None:
                bda_orphaned_arns = list(bda_service.orphaned_blueprint_arns)
            return ConfigActivateResult(
                success=False,
                activated_version=config_version,
                bda_classes_synced=bda_classes_synced,
                bda_classes_failed=bda_classes_failed,
                bda_orphaned_blueprint_arns=bda_orphaned_arns,
                bda_unsent_classes=bda_unsent_classes,
                error=str(e),
            )

    def bootstrap(
        self,
        prompt: str,
        stack_name: Optional[str] = None,
        *,
        class_name: Optional[str] = None,
        field_hints: Optional[List[str]] = None,
        source_profile: Optional[str] = None,
        target_profile: Optional[str] = None,
        doc_count: int = 3,
        quality_threshold: int = 7,
        augment: bool = False,
        model_id: Optional[str] = None,
        generate_test_set: bool = True,
        status_callback: Optional[Callable[[float, str], None]] = None,
        model_lambda_hook_arn: Optional[str] = None,
    ) -> ConfigBootstrapResult:
        """Author a document class from a description and save it to a profile.

        The stack-connected half of ``idp-cli bootstrap`` (Quick Start's CLI
        path): ``idp_common.synthesis.bootstrap.run_bootstrap`` searches the
        catalog for a close class, authors a JSON Schema from ``prompt``, merges it
        into ``target_profile`` (created when it does not exist, from the default
        profile) and, when the document generator is installed and a test-set
        bucket is known, generates a small labelled synthetic test set. It never
        activates the profile.

        Args:
            prompt: Plain-language description of the document type.
            stack_name: Optional stack name override.
            class_name: Document class name to use as ``$id``.
            field_hints: Fields the schema must include.
            source_profile: Existing profile whose classes seed the catalog.
            target_profile: Profile to write (default ``bootstrap-<class>``).
                ``default`` and stack-managed profiles are refused: the result
                has ``success=False`` and says why.
            doc_count: Synthetic documents to generate.
            quality_threshold: Generation quality threshold (1-10).
            augment: Apply image augmentation to generated documents.
            model_id: Bedrock model override for authoring and generation.
            generate_test_set: ``False`` skips the synthetic test set even when
                the generator and a ``TEST_SET_BUCKET`` are available.
            status_callback: ``callable(percent, message)`` for progress.
            model_lambda_hook_arn: Send every schema-authoring and
                catalog-matching model call to this ``GENAIIDP-`` Lambda function
                instead of Bedrock. Implies ``model_id='LambdaHook'`` (any other
                ``model_id`` raises ``ValueError``), and skips the synthetic test
                set, because the document generator calls Bedrock directly.

        Returns:
            ConfigBootstrapResult. ``success`` false carries ``error``; ``success``
            true may still carry a non-fatal note in ``error``.
        """
        import os

        from idp_common.config.configuration_manager import ConfigurationManager
        from idp_common.synthesis import bootstrap as bootstrap_mod

        name = self._client._require_stack(stack_name)
        # Table AND bucket: the save cuts a revision, and a save without
        # CONFIGURATION_BUCKET cannot record one (#1778).
        config_manager = ConfigurationManager(
            table_name=self._configure_config_env(name), region=self._client._region
        )
        test_set_bucket = (
            os.environ.get("TEST_SET_BUCKET") if generate_test_set else None
        )

        request = bootstrap_mod.BootstrapRequest(
            prompt=prompt,
            class_name=class_name,
            field_hints=list(field_hints or []),
            config_version=source_profile,
            target_version=target_profile,
            doc_count=doc_count,
            quality_threshold=quality_threshold,
            augment=augment,
            model_id=model_id,
            model_lambda_hook_arn=model_lambda_hook_arn,
        )
        result = bootstrap_mod.run_bootstrap(
            request,
            config_manager=config_manager,
            test_set_bucket=test_set_bucket,
            status_cb=status_callback,
        )
        return ConfigBootstrapResult(
            success=result.success,
            config_profile=result.config_version,
            class_schema=result.schema,
            resolution_tier=result.resolution_tier,
            catalog_match=result.catalog_match,
            test_set_id=result.test_set_id,
            docs_generated=result.docs_generated,
            generator_available=result.generator_available,
            messages=list(result.messages),
            error=result.error,
        )

    def delete(
        self,
        config_version: Optional[str] = None,
        stack_name: Optional[str] = None,
        *,
        config_profile: Optional[str] = None,
        **kwargs,
    ) -> ConfigDeleteResult:
        """Delete a configuration version from a deployed IDP stack.

        Args:
            config_version: Configuration profile to delete
            config_profile: Configuration profile (the current name for
                config_version; either may be given, not both with different values).
            stack_name: Optional stack name override
            **kwargs: Additional parameters

        Returns:
            ConfigDeleteResult with typed deletion status
        """
        config_version = resolve_config_profile(
            config_profile, config_version, required=True
        )

        name = self._client._require_stack(stack_name)
        self._configure_config_env(name)

        try:
            from idp_common.blueprints.profile_delete import (
                ProfileDeleteRefused,
                delete_profile,
            )
            from idp_common.config.configuration_manager import ConfigurationManager

            manager = ConfigurationManager(region=self._client._region)
            # The web UI's delete, shared: refused while a prefix or attribute
            # mapping names the profile, then the profile, the Blueprint mode
            # project it owns and that project's blueprints. The blueprint names
            # this stack's projects carry start with the stack name, which is how
            # the shared delete recognises the blueprints this stack created; it
            # is passed rather than exported, so it cannot outlive this call.
            try:
                outcome = delete_profile(
                    manager,
                    config_version,
                    region=self._client._region,
                    stack_name=name,
                )
            except ProfileDeleteRefused as refused:
                return ConfigDeleteResult(
                    success=False,
                    deleted_version=config_version,
                    error=refused.message,
                )

            return ConfigDeleteResult(
                success=True,
                deleted_version=config_version,
                message=outcome.message.strip() or None,
                project_arn=outcome.project_arn,
                project_deleted=outcome.project_deleted,
                blueprints_deleted=outcome.blueprints_deleted,
                blueprints_kept=outcome.blueprints_kept,
            )
        except IDPResourceNotFoundError:
            raise
        except Exception as e:
            return ConfigDeleteResult(
                success=False, deleted_version=config_version, error=str(e)
            )

    def _refuse_without_a_real_profile(
        self,
        manager: "ConfigurationManager",
        config_version: Optional[str],
        direction: str,
        mode: str,
    ) -> Optional[ConfigSyncBdaResult]:
        """Refuse a blueprint sync or cleanup whose profile does not exist.

        Returns a failing ``ConfigSyncBdaResult`` to return, or ``None`` to proceed.

        Every direction reads the named profile's classes, and `get_configuration`
        answers `None` for a profile that does not exist, which the service used to
        reduce to an empty class list. For the orphaned-blueprint cleanup that list
        decides what is kept, so every blueprint the stack owns was deleted and the
        answer was `success=True` with a deletion count, which no caller can tell
        apart from a correct one. A sync created a blueprint project for the name and
        a tracking row for a profile nobody has, and `bda_to_idp` in replace mode
        wrote an empty class list into it.

        A name that is not a profile -- a typo in `--config-profile`, or a
        whitespace-only value -- finds no record. That is the likelier input and, for
        the cleanup, the more destructive, because `--config-profile lendnig` deletes
        `lending`'s live blueprints along with everything else. A whitespace-only name
        needs no clause of its own: it is truthy, so it reaches the lookup, and
        `Config#   ` names nothing.

        `None` is not a failed lookup and is checked separately
        (`missing_profile_refusal` does both): `_read_record` builds the key as
        `Config#<version>` only when the version is truthy, so `version=None` reads
        the **bare** `Config` key, which #1230 showed can hold a record nothing else
        can see. `None` reaches here when the caller named no profile and the
        resolution above found none active. An empty *string* does not reach either
        check -- the resolution treats it as "not specified" and substitutes the
        active profile, the same reading `config-download` gives it.

        Deliberately **not** covered: a profile that exists and declares no classes.
        That is a real instruction to keep nothing. The distinction drawn here is
        between "keep nothing" and "could not find out what to keep", which arrive at
        the service identically and have opposite safe actions. The `syncBdaIdp`
        resolver and the service itself refuse the same inputs with the same message.
        """
        from idp_common.blueprints.service import missing_profile_refusal

        if not config_version and direction == "cleanup_orphaned":
            error = (
                "Orphaned-blueprint cleanup needs a configuration profile: its "
                "classes are what decide which blueprints are kept, and no "
                "profile is active on this stack. Name one explicitly. Running "
                "without one would treat every blueprint the stack owns as an "
                "orphan and delete it."
            )
        elif not config_version:
            error = (
                "Blueprint sync needs a configuration profile, and no profile is "
                "active on this stack. Name one explicitly."
            )
        else:
            error = missing_profile_refusal(manager, config_version, direction)
            if error is None:
                return None
            error += " Run `idp-cli config-list` to see the profiles on this stack."

        cleanup = direction == "cleanup_orphaned"
        return ConfigSyncBdaResult(
            success=False,
            direction=direction,
            mode=mode,
            cleanup_deleted_count=0 if cleanup else None,
            cleanup_failed_count=0 if cleanup else None,
            refused=True,
            error=error,
        )

    def sync_blueprints(
        self,
        direction: str = "bidirectional",
        mode: str = "replace",
        config_version: Optional[str] = None,
        stack_name: Optional[str] = None,
        *,
        config_profile: Optional[str] = None,
        **kwargs,
    ) -> ConfigSyncBdaResult:
        """Synchronize document class schemas between IDP configuration and blueprints.

        Performs bidirectional or one-way synchronization between the IDP
        configuration's document classes and the blueprints of its Blueprint mode
        project, on the service the profile's ``blueprint_service`` selects (Amazon
        Bedrock Data Automation or Amazon Textract Insights). ``sync_bda`` is this
        method's former name and remains an alias.

        ``'cleanup_orphaned'`` is not a sync: it deletes every blueprint this stack owns
        that no class in the named profile accounts for and no other project in the
        account associates. A blueprint is the stack's when the profile's project is one
        the stack's configuration table records and associates it, or when a
        replace-mode sync recorded it there after removing it from such a project and
        failing to delete it, which is what makes this the only way to remove such a
        blueprint: it is invisible to every project-scoped read. A blueprint named for
        the stack that neither covers is left alone (#3101). It
        reports its outcome in ``cleanup_deleted_count`` and ``cleanup_failed_count``
        rather than in the class counts, because it processes no classes and reporting
        a blueprint as a synced class is a wrong answer rather than an imprecise one.

        Args:
            direction: Sync direction — ``'bidirectional'`` (default),
                ``'bda_to_idp'``, ``'idp_to_bda'``, or ``'cleanup_orphaned'``.
            mode: Sync mode — ``'replace'`` (default, full alignment) or
                ``'merge'`` (additive, don't delete). Not read for
                ``'cleanup_orphaned'``, which deletes by definition.
            config_version: Configuration profile to sync (default: active version).
                For ``'cleanup_orphaned'`` this is the profile whose classes decide
                which blueprints are orphaned, so naming the wrong one deletes live
                blueprints.
            config_profile: Configuration profile (the current name for
                config_version; either may be given, not both with different values).
            stack_name: Optional stack name override.
            **kwargs: Additional parameters.

        Returns:
            ConfigSyncBdaResult with sync status and details. ``success`` is False,
            and nothing is read from or written to a project, when the profile does
            not exist or none is named and none is active, in every direction;
            ``refused`` is True then, and only then.
        """
        config_version = resolve_config_profile(config_profile, config_version)

        name = self._client._require_stack(stack_name)
        self._configure_config_env(name)

        bda_service = None

        try:
            from idp_common.blueprints.service import (
                BlueprintService,
                classes_not_sent,
            )
            from idp_common.config.configuration_manager import ConfigurationManager

            manager = ConfigurationManager(region=self._client._region)

            # Resolve config version if not provided
            if not config_version:
                for v in manager.list_config_versions():
                    if v.get("isActive"):
                        config_version = v.get("versionName")
                        break

            # Every direction is validated HERE, before the project resolution
            # below, and the placement is the whole of the check. `cleanup_orphaned`
            # is the destructive case and is described first; a sync of a profile
            # that does not exist created a project for the name, and `bda_to_idp`
            # in replace mode wrote a profile record under it.
            #
            # The cleanup decides what is an orphan by building the set of expected
            # blueprint-name prefixes from the named profile's classes, and
            # `cleanup_orphaned_blueprints` reduces a `get_configuration` that
            # answers `None` to `current_classes = []`. An empty expected set means
            # every blueprint the stack owns matches nothing, so all of them are
            # deleted — and it reports `success=True` with a deletion count,
            # which is indistinguishable from having done the right thing.
            #
            # `get_configuration` answers `None` for two different inputs, and both
            # reach that state: `version=None` reads the *bare* `Config` key, which
            # holds nothing on a normal stack; and a `version` naming a profile that
            # does not exist — a typo in `--config-profile`, or a whitespace-only
            # value — finds no record. The second is the likelier one in practice and
            # is the more destructive: `--config-profile lendnig` deletes the live
            # blueprints of `lending` along with everything else.
            #
            # A profile that exists and declares no classes is a different answer and
            # is allowed through: "keep nothing" is a real instruction, and deleting
            # every blueprint the stack owns is the correct response to it. What must not
            # happen is "could not find out what to keep" being executed as if it
            # were that.
            #
            # Before the project resolution because that resolution is not
            # side-effect-free on these inputs: with no ARN recorded it calls
            # `get_or_create_project_for_version(config_version)`, which **creates a
            # BDA project** for a valid name and raises `TypeError` out of
            # `_sanitize_project_name(None)` for `None`. Validating afterwards meant
            # the useful message never arrived and a cleanup could create a project
            # on its way to refusing.
            refusal = self._refuse_without_a_real_profile(
                manager, config_version, direction, mode
            )
            if refusal is not None:
                return refusal

            # Get or create the project ARN, on the service blueprint_service selects
            from idp_common.blueprints.backend import linked_project_for_sync

            bda_project_arn, bda_backend = linked_project_for_sync(
                manager, config_version, direction
            )
            bda_service = BlueprintService(
                dataAutomationProjectArn=bda_project_arn,
                region=self._client._region,
                backend=bda_backend,
                # Passed, never exported: see activate().
                stack_name=name,
            )

            if not bda_project_arn:
                bda_project_arn = bda_service.get_or_create_project_for_version(
                    config_version
                )
                bda_service.dataAutomationProjectArn = bda_project_arn

            # Orphaned-blueprint cleanup is not a sync and shares none of the steps
            # below: it processes no classes, writes no project blueprint list from the
            # configuration, and its outcome is a count of deletions. It is placed
            # after the project-ARN resolution above for the same reason the resolver
            # places it there (sync_bda_idp_resolver/index.py): the cleanup
            # disassociates before deleting, which needs a project to disassociate
            # from.
            if direction == "cleanup_orphaned":
                cleanup = bda_service.cleanup_orphaned_blueprints(
                    version=config_version
                )
                deleted = int(cleanup.get("deleted_count", 0))
                failed = int(cleanup.get("failed_count", 0))
                succeeded = bool(cleanup.get("success", False)) and failed == 0
                if not succeeded:
                    logger.error(
                        "Orphaned blueprint cleanup did not complete: %d deleted, "
                        "%d failed. %s",
                        deleted,
                        failed,
                        cleanup.get("message", ""),
                    )
                return ConfigSyncBdaResult(
                    success=succeeded,
                    direction=direction,
                    mode=mode,
                    cleanup_deleted_count=deleted,
                    cleanup_failed_count=failed,
                    # The blueprints the cleanup could not delete are still orphaned
                    # after it ran, and the ARN is the only way to find one: nothing
                    # project-scoped will ever show it again, which is the premise
                    # #1194 rests on.
                    #
                    # Read off the cleanup's own `details`, NOT off
                    # `bda_service.orphaned_blueprint_arns`. That attribute is written
                    # only by `_synchronize_deletes`, inside
                    # `create_blueprints_from_custom_configuration`, which this path
                    # never calls — so it is `[]` here however the cleanup went, and
                    # reading it reported "0 orphans" beside a non-zero failure count.
                    orphaned_blueprint_arns=_failed_cleanup_arns(cleanup),
                    error=(
                        cleanup.get("message")
                        or f"{failed} orphaned blueprint(s) could not be deleted"
                    )
                    if not succeeded
                    else None,
                )

            # Perform sync
            sync_result = bda_service.create_blueprints_from_custom_configuration(
                sync_direction=direction,
                version=config_version,
                sync_mode=mode,
            )

            # Process results. A class not sent to BDA (no field a blueprint can
            # hold) is a success with no blueprint, so it is counted apart.
            unsent_classes = classes_not_sent(sync_result)
            sync_succeeded = [
                item
                for item in sync_result
                if item.get("status") == "success" and not classes_not_sent([item])
            ]
            sync_failed = [
                item for item in sync_result if item.get("status") != "success"
            ]
            # `class` is read by subscript rather than through a chain of
            # defaults ending in a literal. Every entry the sync appends carries
            # it, on all seven paths that build one, and the two aggregators
            # inside the service subscript that same key to assemble them — so a
            # default here could only ever fire on a future rename, and a default
            # is precisely what let this field report a placeholder for every
            # class indefinitely: a list of plausible-looking names reads as an
            # answer, so nothing ever went looking. A rename is now a sync that
            # reports failure and names the key it could not read, which no
            # caller can mistake for the name of a document class.
            #
            # Re-raised as a `RuntimeError` rather than re-raising the `KeyError`:
            # the handler below stringifies whatever comes out into `error`, which
            # the CLI prints, and `str()` of a `KeyError` is the message wrapped in
            # quotes. Nothing reads the type — this method converts every exception
            # into a result object — so the message is the whole payload.
            try:
                processed_names = [item["class"] for item in sync_result]
            except KeyError as missing_key:
                raise RuntimeError(
                    f"A BDA sync status entry carries no {missing_key} key, so "
                    "the classes the sync processed cannot be named. Those "
                    "entries are produced by "
                    "BlueprintService.create_blueprints_from_custom_configuration; "
                    "a rename of that key has to be made here too."
                ) from missing_key

            classes_synced = len(sync_succeeded)
            classes_failed = len(sync_failed)
            # Blueprints removed from the project that could not then be deleted. Not
            # a class failure — they belong to no class and every class may have
            # synced — so they are reported alongside the result rather than folded
            # into `classes_failed`, which would misreport a class as unsynced.
            orphaned_arns = list(bda_service.orphaned_blueprint_arns)
            if orphaned_arns:
                logger.error(
                    "BDA sync left %d orphaned blueprint(s) in the account; when "
                    "this stack created the profile's project, run the "
                    "orphaned-blueprint cleanup to remove them: %s",
                    len(orphaned_arns),
                    orphaned_arns,
                )

            # Update BDA project ARN status
            if classes_synced > 0 and classes_failed == 0:
                manager.set_bda_project_arn(config_version, bda_project_arn, "synced")
            elif classes_synced > 0:
                manager.set_bda_project_arn(config_version, bda_project_arn, "partial")

            return ConfigSyncBdaResult(
                success=classes_failed == 0,
                direction=direction,
                mode=mode,
                classes_synced=classes_synced,
                classes_failed=classes_failed,
                processed_classes=processed_names,
                unsent_classes=unsent_classes,
                orphaned_blueprint_arns=orphaned_arns,
                error=f"{classes_failed} class(es) failed to sync"
                if classes_failed > 0
                else None,
            )

        except Exception as e:
            logger.error(f"BDA sync failed: {e}")
            # A sync that raised may still have deleted — or failed to delete —
            # blueprints: the deletes happen before the last two steps, both of which
            # can raise. So the orphans are read here as well, off the service, since
            # a raise means the normal return path did not run.
            failed_orphans = (
                list(bda_service.orphaned_blueprint_arns)
                if bda_service is not None
                else []
            )
            if failed_orphans:
                logger.error(
                    "The failed BDA sync left %d orphaned blueprint(s) in the "
                    "account; run the orphaned-blueprint cleanup to remove them: %s",
                    len(failed_orphans),
                    failed_orphans,
                )
            return ConfigSyncBdaResult(
                success=False,
                direction=direction,
                mode=mode,
                orphaned_blueprint_arns=failed_orphans,
                error=str(e),
            )

    #: ``sync_blueprints`` under its name from before Blueprint mode served two
    #: services.
    sync_bda = sync_blueprints

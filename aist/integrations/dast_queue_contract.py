"""
The envelope AIST accepts from the DAST gateway's queue surface.

The queue is deliberately self-describing: the gateway sends the vocabulary, the per-item
affordances and the form fields, and AIST renders them without knowing what a status, a wait reason
or a skill means. That inversion moves the trust boundary rather than removing it -- the payload is
tenant-supplied data driving a superuser-facing page, so every address it carries is checked here,
once, before anything renders it or acts on it.

The shapes are declared as serializers because that is how everything else in ``aist`` states a
payload contract. What they are allowed to say about a value is deliberately narrow. AIST knows the
envelope -- which fields a row has, and whether each one reads as text, a list, a count or a nested
record -- because it lays the page out. It does not know the content, so it declares no format a
value must match, and a bound on display text is a cut, applied so one value cannot
crowd a row out of the page, never a claim about what the gateway may put there. The payload's real
memory guard sits a layer out, where the gateway client refuses a response over 2 MiB before
anything here parses a byte.

The invariant that follows: apart from its ``item_id``, no value costs a row by being too long, too
many or ``null``. Each costs only the excess or itself; a record inside a row that this build cannot
read is left out alone; and additive display members are preserved. That is what keeps an additive
contract change on the gateway side from breaking this page.

Three refusals here are load-bearing rather than hygienic:

- an address that is not relative to the gateway's own ``/integrations/v2/`` prefix, so a descriptor
  can never aim AIST's own outbound request at another host;
- a row with no ``item_id``, because an empty one addresses the run rather than an item, and a row
  kept without a name would offer controls that act on something other than the row they sit on;
- a form field whose name reads like a credential, because the queue has no business asking AIST to
  collect one.

What it deliberately does not refuse: an unknown vocabulary id, action name or icon token, the size
of anything a row carries for display, or members this build does not know. Those are additive by contract -- the renderer
shows the raw id, and a field type it cannot render it shows read-only -- and refusing them would
reintroduce the coupling this surface exists to remove.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from typing import Any

from rest_framework import serializers

logger = logging.getLogger(__name__)

# Addresses arrive relative to this prefix (`runs/<run id>/queue/...`) and are joined onto the
# configured gateway URL. Anything that could leave that subtree is refused rather than rewritten.
GATEWAY_API_PREFIX = "/integrations/v2/"

MAX_PAYLOAD_ITEMS = 500
MAX_ACTIONS_PER_ITEM = 8
MAX_FIELDS_PER_ACTION = 32
MAX_ENUM_VALUES = 1000
MAX_VOCABULARY_ENTRIES = 128
MAX_HISTORY_ROWS = 200
MAX_WORK_SUBJECTS = 64
#: Records of row cards one page may hold, over every nested list together; the log counts those past it.
MAX_CARD_RECORDS = 20_000
#: How many of the records lost inside rows the log explains, for each kind; it counts them all.
MAX_LOGGED_DROPS = 5
MAX_TEXT = 64 * 1024
MAX_ID = 256
#: One entry of a listed value, cut to this. Not a memory guard -- the gateway client already
#: refuses a response over 2 MiB -- just a stop on one entry crowding out the rest of a row.
MAX_LIST_ENTRY = 2048

#: Form controls this build knows how to render. A field of any other type is kept and shown
#: read-only, so a type the gateway adds later degrades instead of disappearing.
RENDERABLE_FIELD_TYPES = frozenset({"text", "enum", "bool", "int"})

#: Methods the gateway may ask AIST to send. Anything else is a contract error, not a new feature.
ALLOWED_METHODS = ("GET", "POST", "PATCH", "DELETE")

#: `QueueMutation`'s own fields; everything else a form declares travels under `changes`.
MUTATION_TOP_LEVEL_FIELDS = frozenset({"request_id", "expected_revision", "reason", "comment"})

#: A form field named like this would mean the queue is asking AIST to collect a credential.
_CREDENTIAL_FIELD_HINTS = ("password", "secret", "token", "credential", "passphrase", "private_key")


class DastQueueContractError(ValueError):

    """A queue payload AIST will not render. ``code`` is stable and safe to show."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def validate_relative_href(value: str, *, namespace: str = "runs", allow_collection: bool = False) -> str:
    """
    A gateway-issued address, proven to stay inside ``/integrations/v2/``.

    The affordance contract only works while AIST calls back addresses it was given instead of
    composing them, and that is only safe while the address cannot leave the gateway. An absolute
    URL, a scheme-relative or root-relative one, a traversal, or anything carrying a query or a
    fragment is refused here; the caller joins what survives onto the configured gateway URL.
    """
    href = (value or "").strip()
    lowered = href.lower()
    if not href:
        msg = "href is empty"
        raise serializers.ValidationError(msg)
    if "://" in lowered or lowered.startswith(("//", "/", "\\")):
        msg = f"href must be relative to {GATEWAY_API_PREFIX}"
        raise serializers.ValidationError(msg)
    if any(segment in {"", ".", ".."} for segment in href.split("/")):
        msg = "href must not traverse or hold an empty segment"
        raise serializers.ValidationError(msg)
    if any(character in href for character in "?#\n\r\t \\"):
        msg = "href must be a plain path"
        raise serializers.ValidationError(msg)
    if "%" in href:
        # `requests` decodes percent-escapes while preparing the URL, so `%2e%2e` would arrive at
        # the gateway as `..` and leave this prefix after the server normalises it. A gateway
        # address names run and item ids from a plain alphabet and never needs an escape, so the
        # escape itself is the refusal rather than a decode-then-check dance.
        msg = "href must not contain percent-escapes"
        raise serializers.ValidationError(msg)
    if not ((allow_collection and href == namespace) or href.startswith(namespace + "/")):
        msg = f"href must address {namespace}"
        raise serializers.ValidationError(msg)
    return href


def validate_onboarding_href(value: str, *, task_id: str) -> str:
    """Validate a provider address within the authorized conversation or creation collection."""
    href = validate_relative_href(value, namespace="onboarding/tasks", allow_collection=True)
    prefix = f"onboarding/tasks/{task_id}" if task_id else "onboarding/tasks"
    if href != prefix and (not task_id or not href.startswith(prefix + "/")):
        msg = "Action addresses a different onboarding task."
        raise serializers.ValidationError(msg)
    return href


def validate_form_field_name(value: str) -> str:
    name = (value or "").strip()
    if not name:
        msg = "field name is empty"
        raise serializers.ValidationError(msg)
    if any(hint in name.lower() for hint in _CREDENTIAL_FIELD_HINTS):
        msg = f"field {name!r} asks for a credential"
        raise serializers.ValidationError(msg)
    return name


class BoundedTextField(serializers.CharField):

    """
    Free text that is cut to its bound instead of refusing the payload it arrived in.

    The bound exists so one value cannot crowd out a row, not to police wording. An objective or a
    verdict's conclusion that came out longer than expected is still worth showing: cutting it costs
    the operator a few words, while refusing it would blank the whole queue because somebody wrote a
    long sentence. ``null`` reads as a missing key, because a gateway with no value for a field
    means the same thing either way and losing a row over the difference tells the operator less.

    Nothing AIST addresses is declared this way. An address is a strict field with its own
    validator, so a cut here can never aim a request somewhere else.
    """

    def __init__(self, limit: int = MAX_TEXT, **kwargs: Any):
        self.limit = limit
        kwargs.setdefault("allow_blank", True)
        kwargs.setdefault("required", False)
        kwargs.setdefault("default", "")
        kwargs.setdefault("trim_whitespace", False)
        super().__init__(**kwargs)

    def validate_empty_values(self, data: Any) -> tuple[bool, Any]:
        if data is None:
            return True, ""
        return super().validate_empty_values(data)

    def to_internal_value(self, data: Any) -> str:
        return super().to_internal_value(data)[: self.limit]


def _text(limit: int = MAX_TEXT, **kwargs: Any) -> serializers.CharField:
    """Optional free text, cut to ``limit``. Absent and empty are the same thing in this payload."""
    return BoundedTextField(limit, **kwargs)


class BoundedListField(serializers.ListField):

    """
    Values the gateway lists for a row, cut to their bounds instead of costing the row.

    A row's scope, its inputs, the plan rows it covers, the results it owes: all of them are shown
    in the detail dialog and searched over, and nothing is ever addressed through them. So AIST
    declares no shape for what they hold. The list is cut to its length and each entry to its own,
    and an entry that is not a scalar is left out rather than taken as grounds to lose the row -- a
    gateway that starts listing records where it listed strings is making an additive change, which
    is exactly what this surface exists to survive.
    """

    def __init__(self, limit: int, entry_limit: int = MAX_LIST_ENTRY, **kwargs: Any):
        self.limit = limit
        kwargs.setdefault("child", BoundedTextField(entry_limit))
        kwargs.setdefault("required", False)
        kwargs.setdefault("default", list)
        super().__init__(**kwargs)

    def validate_empty_values(self, data: Any) -> tuple[bool, Any]:
        if data is None:
            return True, []
        return super().validate_empty_values(data)

    def to_internal_value(self, data: Any) -> list[str]:
        if isinstance(data, list):
            data = [entry for entry in data if isinstance(entry, (str, int, float))
                    and not isinstance(entry, bool)][: self.limit]
        return super().to_internal_value(data)


class BoundedCountField(serializers.IntegerField):

    """
    A number the gateway reports, with no range declared.

    Absent, empty and ``null`` all read as zero. Nothing else is asserted: what counts as a sensible
    attempt count or revision is the gateway's to decide, and a row withheld over a number that
    looks wrong would tell the operator less than showing them the number does.
    """

    def __init__(self, **kwargs: Any):
        kwargs.setdefault("required", False)
        kwargs.setdefault("default", 0)
        super().__init__(**kwargs)

    def validate_empty_values(self, data: Any) -> tuple[bool, Any]:
        if data is None:
            return True, 0
        return super().validate_empty_values(data)


def _values(limit: int, entry_limit: int = MAX_LIST_ENTRY) -> serializers.ListField:
    """Values the gateway lists for display: at most ``limit``, each cut to ``entry_limit``."""
    return BoundedListField(limit, entry_limit)


def _count(**kwargs: Any) -> serializers.IntegerField:
    return BoundedCountField(**kwargs)


class _PageReading:

    """What reading one page has used and left out, over all its lists together, however deeply they nest."""

    def __init__(self):
        self.card_room = MAX_CARD_RECORDS
        self._left_out: Counter[str] = Counter()
        self._explained: defaultdict[str, list[str]] = defaultdict(list)

    def card_records(self, data: list[Any]) -> list[Any]:
        """As many of these as the page still has room for."""
        taken = data[: self.card_room]
        self.card_room -= len(taken)
        if len(taken) < len(data):
            self.leave_out("card record", f"past the {MAX_CARD_RECORDS} a page may hold", count=len(data) - len(taken))
        return taken

    def leave_out(self, noun: str, reason: str, *, count: int = 1, explain: int = MAX_LOGGED_DROPS) -> None:
        self._left_out[noun] += count
        if len(self._explained[noun]) < explain:
            self._explained[noun].append(reason)

    def log(self) -> None:
        for noun, count in self._left_out.items():
            logger.warning(
                "DAST queue: left out %d %s record(s) this build cannot show: %s",
                count, noun, "; ".join(self._explained[noun]),
            )


def _each(
    serializer_class: type[serializers.Serializer],
    rows: list[Any],
    label: str,
    identity: str = "",
    *,
    reading: _PageReading,
    explain: int = MAX_PAYLOAD_ITEMS,
) -> tuple[list[Any], list[str]]:
    """
    Validate rows one at a time, keeping the ones this build can read.

    A page is a list of independent things. Refusing all of them because one carries a shape this
    build has never seen would turn an additive change on the gateway side into a blank screen,
    which is the failure this whole surface exists to avoid.

    What was left out comes back by identity rather than as a tally, and the log names it too. A
    bare count tells an operator that something is missing and leaves them to work out what; the id
    is what makes the next question -- why this row -- answerable at all.
    """
    serializer = serializer_class(context={"reading": reading})
    kept, dropped = [], []
    for row in rows:
        try:
            if not isinstance(row, dict):
                msg = "not an object"
                raise serializers.ValidationError(msg)
            kept.append(serializer.run_validation(row))
        except serializers.ValidationError as refused:
            named = str(row.get(identity) or "")[:MAX_ID] if isinstance(row, dict) and identity else ""
            dropped.append(named)
            reading.leave_out(label, f"{named or 'unidentified'!r}: {str(refused.detail)[:200]}", explain=explain)
    return kept, dropped


class RecordListField(serializers.ListField):

    """
    Records the gateway lists inside a row, each kept or left out on its own.

    A result this build cannot read, or an action it will not send, must cost that one record --
    not the row it sits on.
    """

    def __init__(
        self, serializer_class: type[serializers.Serializer], noun: str, identity: str = "",
        *, limit: int, **kwargs: Any,
    ):
        self.serializer_class, self.noun, self.identity, self.limit = serializer_class, noun, identity, limit
        kwargs.setdefault("required", False)
        kwargs.setdefault("default", list)
        super().__init__(child=serializers.JSONField(), **kwargs)

    def run_validation(self, data: Any = serializers.empty) -> list[Any]:
        if data is not serializers.empty and not isinstance(data, list):
            if data is not None:
                self.context["reading"].leave_out(self.noun, "not a list")
            data = []
        return super().run_validation(data)

    def run_child_validation(self, data: list[Any]) -> list[Any]:
        return _each(
            self.serializer_class, data[: self.limit], self.noun, self.identity,
            reading=self.context["reading"], explain=MAX_LOGGED_DROPS,
        )[0]


class CardListField(RecordListField):

    """A list of a row's card. These nest, so what bounds them is one allowance for the whole page."""

    def __init__(self, serializer_class: type[serializers.Serializer], noun: str, identity: str = "", **kwargs: Any):
        super().__init__(serializer_class, noun, identity, limit=MAX_CARD_RECORDS, **kwargs)

    def run_child_validation(self, data: list[Any]) -> list[Any]:
        return super().run_child_validation(self.context["reading"].card_records(data))


class ProviderDocumentSerializer(serializers.Serializer):

    """Keep additive display data; declared fields still pass their boundary checks."""

    def to_internal_value(self, data: Any) -> dict[str, Any]:
        validated = super().to_internal_value(data)
        return {**{key: value for key, value in data.items() if key not in self.fields}, **validated}


class EnumValueSerializer(ProviderDocumentSerializer):
    id = _text(MAX_ID)
    title = _text(512)


class ActionFieldSerializer(ProviderDocumentSerializer):

    """One control a form offers, exactly as the gateway described it."""

    name = serializers.CharField(max_length=64, validators=[validate_form_field_name])
    type = _text(32)
    required = serializers.BooleanField(required=False, default=False)
    read_only = serializers.BooleanField(required=False, default=False)
    max_length = _count()
    values_from = _text(MAX_ID)
    help = _text(4096)
    values = EnumValueSerializer(many=True, required=False, default=list)
    # A value can be text, a number, a flag or a list of ids, so it is carried through as-is and
    # rendered by type rather than re-typed here.
    value = serializers.JSONField(required=False, default="")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # `renderable` says whether this build has a control for the declared type. A field it
        # cannot render is shown read-only rather than dropped, so a newer type still reaches the
        # operator instead of vanishing from the form.
        attrs["renderable"] = bool(attrs["read_only"] or attrs["type"] in RENDERABLE_FIELD_TYPES)
        return attrs


class AffordanceSerializer(ProviderDocumentSerializer):

    """What may be done to one item, with the address and the exact fields it takes."""

    name = _text(MAX_ID)
    method = serializers.ChoiceField(choices=ALLOWED_METHODS)
    href = serializers.CharField(max_length=1024, validators=[validate_relative_href])
    fields = ActionFieldSerializer(many=True, required=False, default=list)

    def validate_fields(self, value: list[Any]) -> list[Any]:
        # Cut rather than refused: an action with an over-full form is still an action worth
        # offering, and refusing it here would take the control off the row entirely.
        return value[:MAX_FIELDS_PER_ACTION]


class VocabularyEntrySerializer(ProviderDocumentSerializer):

    """One id's wording: how it reads, what it means, and which generic icon stands for it."""

    id = _text(MAX_ID)
    label = _text(512)
    help = _text(4096)
    icon = _text(MAX_ID)
    severity = _text(32)
    group = _text(32)


class ClientHintsSerializer(ProviderDocumentSerializer):

    """
    How often the gateway wants to be asked, and how big a page it will serve.

    Both are clamped rather than range-checked. The gateway is entitled to change its own cadence,
    and a value outside what this page can usefully do is not a reason to refuse the descriptor and
    leave the operator with nothing -- it is a reason to poll at the nearest cadence that works.
    """

    poll_interval_seconds = serializers.IntegerField(min_value=0, required=False, default=60)
    max_items_per_page = serializers.IntegerField(min_value=1, required=False, default=100)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        attrs["poll_interval_seconds"] = min(max(attrs["poll_interval_seconds"] or 60, 15), 600)
        attrs["max_items_per_page"] = min(attrs["max_items_per_page"], MAX_PAYLOAD_ITEMS)
        return attrs


class ExecutionFactsSerializer(ProviderDocumentSerializer):
    claim_statuses = _values(32)
    parallel_contracts = _values(32)
    serial_note = _text(4096)
    parallel_note = _text(4096)
    session_capacity = _count()


class MutationEnvelopeSerializer(ProviderDocumentSerializer):
    fields = ActionFieldSerializer(many=True, required=False, default=list)


class ActionCatalogEntrySerializer(ProviderDocumentSerializer):
    title = _text(256)
    verb = _text(256)
    short_verb = _text(64)
    icon = _text(MAX_ID)
    danger = serializers.BooleanField(required=False, default=False)
    effect = _text(8192)


class CardFieldSerializer(ProviderDocumentSerializer):

    """One of a row's own fields as a card shows it."""

    name = _text(MAX_ID)
    label = _text(512)
    kind = _text(MAX_ID)
    vocabulary = _text(MAX_ID)


class QueueDescriptorSerializer(ProviderDocumentSerializer):

    """The run's description of its own queue."""

    contract_version = _text(32)
    descriptor_digest = _text(128)
    run_state = _text(MAX_ID)
    capabilities = _values(32)
    client_hints = ClientHintsSerializer(required=False, default=dict)
    mutation_envelope = MutationEnvelopeSerializer(required=False, default=dict)
    execution = ExecutionFactsSerializer(required=False, default=dict)
    # Dimension names and enum keys are the gateway's to choose, so both are dictionaries whose
    # keys travel as data rather than as declared fields.
    vocabulary = serializers.DictField(
        child=VocabularyEntrySerializer(many=True), required=False, default=dict,
    )
    enums = serializers.DictField(child=EnumValueSerializer(many=True), required=False, default=dict)
    run_actions = AffordanceSerializer(many=True, required=False, default=list)
    action_catalog = serializers.DictField(child=ActionCatalogEntrySerializer(), required=False, default=dict)
    card_fields = serializers.DictField(child=CardFieldSerializer(many=True), required=False, default=dict)

    def validate_vocabulary(self, value: dict[str, Any]) -> dict[str, Any]:
        for dimension, entries in value.items():
            if len(entries) > MAX_VOCABULARY_ENTRIES:
                msg = f"{dimension} holds more than {MAX_VOCABULARY_ENTRIES} entries"
                raise serializers.ValidationError(msg)
        return value

    def validate_enums(self, value: dict[str, Any]) -> dict[str, Any]:
        for key, entries in value.items():
            if len(entries) > MAX_ENUM_VALUES:
                msg = f"{key} holds more than {MAX_ENUM_VALUES} values"
                raise serializers.ValidationError(msg)
        return value


class WorkSubjectSerializer(ProviderDocumentSerializer):

    """A result this work owes, recorded, or was raised from."""

    role = _text(MAX_ID)
    verdict_id = _text(MAX_ID)
    item = _text(2048)
    target = _text(1024)
    status = _text(MAX_ID)
    conclusion = _text(8192)


class CardLinkSerializer(ProviderDocumentSerializer):
    item_id = serializers.CharField(max_length=MAX_ID)
    label = _text()


class CardFactSerializer(ProviderDocumentSerializer):

    """One labelled fact: a text, rows it points at, or both."""

    label = _text(512)
    text = _text()
    links = CardListField(CardLinkSerializer, "card link", "item_id")


class CardEntrySerializer(ProviderDocumentSerializer):

    """The facts about one thing; without a title they are about the row itself."""

    id = serializers.CharField(max_length=MAX_ID)
    title = _text()
    facts = CardListField(CardFactSerializer, "card fact")


class CardGroupSerializer(ProviderDocumentSerializer):
    heading = VocabularyEntrySerializer(required=False, allow_null=True, default=None)
    total = serializers.JSONField(required=False, allow_null=True, default=None)
    entries = CardListField(CardEntrySerializer, "card entry", "id")
    #: The place whose fields the descriptor's `card_fields` lists; blank where the group shows none.
    row_fields = _text(MAX_ID)

    def validate_total(self, value: Any) -> int | None:
        return value if type(value) is int else None


class CardSectionSerializer(ProviderDocumentSerializer):

    """One block of a row's card. What it is about is the gateway's to say; only its shape is declared."""

    title = _text(512)
    tags = CardListField(VocabularyEntrySerializer, "card tag", default=serializers.empty)
    groups = CardListField(CardGroupSerializer, "card group")


class RowPresentationSerializer(ProviderDocumentSerializer):

    """How the gateway draws a row. Nothing is addressed through it, so it never costs the row."""

    sections = CardListField(CardSectionSerializer, "card section", default=serializers.empty)

    def run_validation(self, data: Any = serializers.empty) -> dict[str, Any]:
        return super().run_validation(data if data is serializers.empty or isinstance(data, dict) else {})


class TokenSplitSerializer(serializers.Serializer):

    """A job's tokens as DAST splits them, every part a count."""

    total = serializers.IntegerField(min_value=0)
    accepted = serializers.IntegerField(min_value=0)
    discarded = serializers.IntegerField(min_value=0)
    running = serializers.IntegerField(min_value=0)


def token_split(value: Any) -> dict[str, int] | None:
    """
    A row's ``tokens`` as AIST orders and shows them, or ``None`` when it is not a full split of counts.

    A split this build cannot read costs that figure, never the row it sits on.
    """
    split = TokenSplitSerializer(data=value)
    return dict(split.validated_data) if isinstance(value, dict) and split.is_valid() else None


class QueueItemSerializer(ProviderDocumentSerializer):

    """One queue row: a job, work the run owes, a pause, or a lead it would not admit."""

    # The one value on a row that AIST addresses through: it is re-read from the gateway to resolve
    # a command, and an empty one means something else entirely -- a command aimed at the run
    # rather than at any item. So this is the row's address and refuses rather than degrades. A row
    # that cannot be named cannot be commanded or pointed at, and keeping it would offer the
    # operator controls that quietly act on the whole run.
    item_id = serializers.CharField(max_length=MAX_ID, trim_whitespace=False)
    type = _text(MAX_ID)
    status = _text(MAX_ID)
    wait_reason = _text(MAX_ID)
    phase = _text(MAX_ID)
    purpose = _text(MAX_ID)
    agent_contract = _text(MAX_ID)
    origin = _text(MAX_ID)
    executor = _text(MAX_ID)
    queue_name = _text(MAX_ID)
    queue_item = _text(4096)
    objective = _text()
    operator_note = _text()
    skill = _text(MAX_ID)
    scope = _values(128)
    inputs = _values(128)
    plan_rows = _values(128)
    required_outputs = _values(64)
    concurrency_key = _text(MAX_ID)
    parent_job_id = _text(MAX_ID)
    dependent_jobs = _values(128)
    lead_depth = _count()
    deferred_from_run = _text(MAX_ID)
    disposition = _text(MAX_ID)
    disposition_reason = _text()
    attempt = _count()
    futile_attempts = _count()
    publication_failures = _count()
    session_count = _count()
    not_before = _text(64)
    updated_at = _text(64)
    created_at = _text(64)
    released_at = _text(64)
    actor = _text(256)
    reason = _text()
    tokens = serializers.JSONField(required=False, allow_null=True)
    work_subjects = RecordListField(WorkSubjectSerializer, "work subject", "verdict_id", limit=MAX_WORK_SUBJECTS)
    actions = RecordListField(AffordanceSerializer, "action", "name", limit=MAX_ACTIONS_PER_ITEM)
    presentation = RowPresentationSerializer(required=False)

    def validate_tokens(self, value: Any) -> dict[str, int] | None:
        return token_split(value)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        # A split this build cannot read leaves the row as a row with no figure, never a null one.
        if "tokens" in attrs and attrs["tokens"] is None:
            del attrs["tokens"]
        return attrs


class QueueReceiptSerializer(ProviderDocumentSerializer):

    """One operator command as the run recorded it."""

    request_id = _text(MAX_ID)
    actor = _text(256)
    action = _text(MAX_ID)
    item_id = _text(MAX_ID)
    reason = _text()
    created_at = _text(64)
    before_revision = _count()
    revision = _count()
    status = _text(MAX_ID)


class QueueCountsSerializer(ProviderDocumentSerializer):
    by_status = serializers.DictField(child=serializers.IntegerField(min_value=0), required=False, default=dict)
    planned = _count()
    total = _count()


class HandoffSerializer(ProviderDocumentSerializer):
    handoff_id = _text(MAX_ID)
    state = _text(MAX_ID)
    reserved_run = _text(MAX_ID)
    accepted_job = _text(MAX_ID)
    blocked_reason = _text()


class QueuePageSerializer(ProviderDocumentSerializer):

    """One page of the queue."""

    run_id = _text(MAX_ID)
    revision = _count()
    # `state` is the queue's (active / pausing / paused); `run_state` is the run's own lifecycle.
    # A finished run with no operator pause still reports state "active", so the two disagreeing is
    # the normal case and the page must read `run_state` to know the run is over.
    state = _text(MAX_ID)
    run_state = _text(MAX_ID)
    mutations_frozen = serializers.BooleanField(required=False, default=False)
    descriptor_digest = _text(128)
    total = _count()
    uncovered = _count()
    context_revision = _count()
    next_offset = serializers.IntegerField(min_value=0, required=False, allow_null=True, default=None)
    counts = QueueCountsSerializer(required=False, default=dict)
    # Each row is validated on its own, so a row shaped in a way this build cannot read costs that
    # row rather than the whole queue. `dropped_rows` says how many were left out, because silently
    # showing 499 of 500 items would be worse than saying so.
    items = serializers.ListField(child=serializers.JSONField(), required=False, default=list)
    history = serializers.ListField(child=serializers.JSONField(), required=False, default=list)
    handoffs = serializers.ListField(child=serializers.JSONField(), required=False, default=list)

    # All three are cut rather than refused. The envelope's own `total` already says the run owns
    # more than is listed, and a queue that outgrew this build is still worth most of a page.
    def validate_items(self, value: list[Any]) -> list[Any]:
        return value[:MAX_PAYLOAD_ITEMS]

    def validate_history(self, value: list[Any]) -> list[Any]:
        return value[:MAX_HISTORY_ROWS]

    def validate_handoffs(self, value: list[Any]) -> list[Any]:
        return value[:MAX_HISTORY_ROWS]


class QueueRefusalSerializer(ProviderDocumentSerializer):

    """A typed refusal, kept whole so a form can point at the field that caused it."""

    code = _text(MAX_ID)
    message = _text(4096)
    retryable = serializers.BooleanField(required=False, default=False)
    field = _text(MAX_ID)
    allowed = _values(MAX_ENUM_VALUES)


def _validated(serializer_class: type[serializers.Serializer], payload: Any, code: str) -> dict[str, Any]:
    serializer = serializer_class(data=payload if isinstance(payload, dict) else {})
    if not isinstance(payload, dict) or not serializer.is_valid():
        detail = "payload is not a JSON object" if not isinstance(payload, dict) else str(serializer.errors)[:400]
        raise DastQueueContractError(code, detail)
    return serializer.validated_data


def normalise_descriptor(payload: Any) -> dict[str, Any]:
    return _validated(QueueDescriptorSerializer, payload, "QUEUE_DESCRIPTOR_INVALID")


def normalise_page(payload: Any) -> dict[str, Any]:
    """
    One page: its envelope validated as a whole, its rows one at a time.

    The envelope carries the revision a command is decided against, so a page whose envelope is
    unreadable is refused. The rows are independent, so each is kept or dropped on its own and
    ``dropped_rows`` reports how many this build could not read, and ``dropped_ids`` names them so
    the page can say which row it is not showing.
    """
    page = _validated(QueuePageSerializer, payload, "QUEUE_PAGE_INVALID")
    reading = _PageReading()
    items, dropped = _each(QueueItemSerializer, page["items"], "item", "item_id", reading=reading)
    history, _ = _each(QueueReceiptSerializer, page["history"], "receipt", "request_id", reading=reading)
    handoffs, _ = _each(HandoffSerializer, page["handoffs"], "handoff", "handoff_id", reading=reading)
    reading.log()
    page["items"] = items
    page["history"] = history
    page["handoffs"] = handoffs
    page["dropped_rows"] = len(dropped)
    page["dropped_ids"] = [name for name in dropped if name]
    return page


def normalise_receipt(payload: Any) -> dict[str, Any]:
    return _validated(QueueReceiptSerializer, payload, "QUEUE_RECEIPT_INVALID")


def normalise_refusal(payload: Any) -> dict[str, Any]:
    return _validated(QueueRefusalSerializer, payload, "QUEUE_REFUSAL_INVALID")


def href_addresses_run(href: str, run_id: str) -> bool:
    """
    Whether this address stays inside the run the caller was authorized for.

    A payload for one pipeline's run must not aim a command at another run on the same gateway:
    the caller passed AIST's check for this pipeline only, and the other run may belong to a project
    it may not operate.
    """
    return bool(run_id) and href.startswith(f"runs/{run_id}/")


def find_affordance(*, actions: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    """
    The action this item advertises under ``name``, or nothing.

    A command never carries an address from the browser: the caller re-reads the item and takes the
    method and href from what the gateway published for it. A name the gateway did not offer has no
    address here, which is how an action nobody was granted stays unreachable.
    """
    for action in actions:
        if action.get("name") == name:
            return action
    return None


def submitted_values(
    action: dict[str, Any],
    values: dict[str, Any],
    *,
    enums: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    The subset of ``values`` this action declared writable, validated against its own fields.

    Anything else the browser sent is dropped rather than forwarded: the gateway would refuse a field
    it never offered, and forwarding it would make AIST the author of a request it cannot justify.
    The declared fields are turned into a serializer, so the lengths, types and options the gateway
    stated are the ones enforced, instead of a second rule-set written here. ``enums`` resolves a
    field that names its options by key (``values_from``) rather than carrying them inline.
    """
    declared = {
        field["name"]: field
        for field in action.get("fields", [])
        if not field.get("read_only") and field.get("renderable")
    }
    form: dict[str, Any] = {}
    for name, field in declared.items():
        required = bool(field.get("required"))
        optional: dict[str, Any] = {"required": True} if required else {"required": False, "default": ""}
        if field["type"] == "bool":
            form[name] = serializers.BooleanField(required=required, **({} if required else {"default": False}))
            continue
        if field["type"] == "int":
            form[name] = serializers.IntegerField(
                min_value=0, required=required, **({} if required else {"default": 0}),
            )
            continue
        options = field.get("values") or (enums or {}).get(field.get("values_from")) or []
        if field["type"] == "enum" and options:
            form[name] = serializers.ChoiceField(
                choices=[entry["id"] for entry in options], allow_blank=not required, **optional,
            )
            continue
        declared_length = field.get("max_length") or 0
        form[name] = serializers.CharField(
            # A length the gateway did not state, or stated as nonsense, is no length at all --
            # a form that refuses every value it is given helps nobody.
            max_length=declared_length if declared_length > 0 else MAX_TEXT,
            allow_blank=not required,
            trim_whitespace=False,
            **optional,
        )
    serializer = type("SubmittedValues", (serializers.Serializer,), form)(
        data={name: values[name] for name in declared if name in values},
    )
    if not serializer.is_valid():
        code = "QUEUE_FIELD_INVALID"
        raise DastQueueContractError(code, str(serializer.errors)[:400])
    return {
        name: value
        for name, value in serializer.validated_data.items()
        if value or declared[name]["required"]
    }

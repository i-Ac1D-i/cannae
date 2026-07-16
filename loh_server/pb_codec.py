"""Protobuf encode/decode for the POST /api binary frame. Ports cannae utils/proto.ts.

cannae uses protobuf.js, which loads the .proto at runtime and exposes fields
as camelCase JSON. We instead compile the (protoc-fixed) .proto to _pb2 modules
and use google.protobuf.json_format, whose default jsonName mapping is *also*
camelCase — so the dict shapes match protobuf.js field-for-field and the ported
handlers keep the exact same camelCase keys.

Wire equivalence, not byte-equivalence: both sides key by field number, so field
ordering differences inside a message are irrelevant to the client's decoder.
"""
import sys
from pathlib import Path

from google.protobuf import json_format

# The generated cannae_protocol_pb2 does flat `import cannae_gamedata_pb2` /
# `import cannae_share_pb2`, so the pb/ dir must be importable directly.
_PB_DIR = Path(__file__).resolve().parent / "pb"
if str(_PB_DIR) not in sys.path:
    sys.path.insert(0, str(_PB_DIR))

import cannae_protocol_pb2 as _pb  # noqa: E402

Request = _pb.Request
Response = _pb.Response
MultipleResponse = _pb.MultipleResponse


def decode_request(raw: bytes) -> dict:
    """Decode a Request frame to a camelCase dict (protobuf.js toJSON parity).

    64-bit ints come back as strings, enums as their symbolic names, and unset /
    default-valued fields are omitted — all matching protobuf.js defaults.
    """
    msg = _pb.Request()
    msg.ParseFromString(raw)
    return json_format.MessageToDict(msg, preserving_proto_field_name=False)


def encode_multiple_response(payload: dict) -> bytes:
    """Encode a MultipleResponse dict (camelCase keys) to wire bytes.

    ignore_unknown_fields mirrors protobuf.js fromObject leniency: a key not in
    the schema is dropped rather than raising, keeping the error/echo paths in
    the builder from crashing on best-effort bodies.
    """
    msg = json_format.ParseDict(
        payload, _pb.MultipleResponse(), ignore_unknown_fields=True
    )
    return msg.SerializeToString()


def decode_multiple_response(raw: bytes) -> dict:
    """Inverse of encode_multiple_response — used by wire-trace / verification."""
    msg = _pb.MultipleResponse()
    msg.ParseFromString(raw)
    return json_format.MessageToDict(msg, preserving_proto_field_name=False)

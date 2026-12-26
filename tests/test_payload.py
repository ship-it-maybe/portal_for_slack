from core.services.payload import decode_payload, encode_payload


def test_payload_roundtrip():
    data = {"team_id": 42, "author": "U123", "tail": "привет", "urgent": True}
    assert decode_payload(encode_payload(data)) == data


def test_payload_unicode():
    data = {"q": "как быть с «ёлочкой»?"}
    assert decode_payload(encode_payload(data)) == data

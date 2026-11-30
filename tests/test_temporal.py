import torch
from diffusers.models.attention_processor import Attention, AttnProcessor2_0

from backend.temporal import TemporalAttentionBank, TemporalSelfAttention


def test_first_frame_matches_original_attention_and_history_is_bounded():
    torch.manual_seed(7)
    attn = Attention(query_dim=16, heads=2, dim_head=8)
    base = AttnProcessor2_0()
    bank = TemporalAttentionBank(token_limit=8)
    processor = TemporalSelfAttention(bank, "self", base)
    x = torch.randn(1, 40, 16)
    with torch.inference_mode():
        bank.begin(True)
        expected = base(attn, x)
        actual = processor(attn, x)
        torch.testing.assert_close(actual, expected)
        bank.commit()
        for _ in range(12):
            bank.begin(True)
            processor(attn, torch.randn_like(x))
            bank.commit()
    assert len(bank.anchor) == len(bank.previous) == 1
    assert not bank.pending
    for key, value in [*bank.anchor.values(), *bank.previous.values()]:
        assert key.shape[2] <= 8 and value.shape[2] <= 8


def test_rejected_frame_does_not_replace_accepted_history_and_reset_clears_all():
    attn = Attention(query_dim=16, heads=2, dim_head=8)
    bank = TemporalAttentionBank(token_limit=8)
    processor = TemporalSelfAttention(bank, "self", AttnProcessor2_0())
    with torch.inference_mode():
        bank.begin(True)
        processor(attn, torch.randn(1, 16, 16))
        bank.commit()
        accepted_key = bank.previous[("self", 0)][0].clone()
        bank.begin(True)
        processor(attn, torch.randn(1, 16, 16))
        bank.begin(True)  # next input after rejection, deliberately no commit
        torch.testing.assert_close(bank.previous[("self", 0)][0], accepted_key)
    bank.reset()
    assert not bank.anchor and not bank.previous and not bank.pending and not bank.calls


def test_disabling_temporal_attention_uses_original_processor():
    attn = Attention(query_dim=16, heads=2, dim_head=8)
    base = AttnProcessor2_0()
    bank = TemporalAttentionBank()
    processor = TemporalSelfAttention(bank, "self", base)
    x = torch.randn(1, 16, 4, 4)
    with torch.inference_mode():
        bank.begin(False)
        torch.testing.assert_close(processor(attn, x), base(attn, x))
    assert not bank.pending

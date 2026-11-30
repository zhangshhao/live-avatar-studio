"""Bounded cross-frame self-attention cache for low-step image diffusion.

This is inference-time feature reuse, not a trained video model. Cache state is
committed only when an output frame is accepted, and cleared at session/config changes.
"""

import torch
from torch.nn import functional as F


class TemporalAttentionBank:
    def __init__(self, token_limit=256):
        self.token_limit = token_limit
        self.anchor = {}
        self.previous = {}
        self.pending = {}
        self.calls = {}
        self.enabled = False
        self.weight = 0.35

    def begin(self, enabled=True):
        self.enabled = enabled
        self.calls.clear()
        self.pending.clear()

    def reset(self):
        self.anchor.clear()
        self.previous.clear()
        self.pending.clear()
        self.calls.clear()

    def commit(self):
        if self.enabled:
            if not self.anchor:
                self.anchor = dict(self.pending)
            self.previous = dict(self.pending)
        self.pending.clear()

    def install(self, unet):
        from diffusers.models.attention_processor import AttnProcessor2_0

        processors = dict(unet.attn_processors)
        for name, processor in processors.items():
            if name.endswith("attn1.processor") and isinstance(processor, AttnProcessor2_0):
                processors[name] = TemporalSelfAttention(self, name, processor)
        unet.set_attn_processor(processors)


class TemporalSelfAttention:
    def __init__(self, bank, name, fallback):
        self.bank = bank
        self.name = name
        self.fallback = fallback

    def __call__(
        self,
        attn,
        hidden_states,
        encoder_hidden_states=None,
        attention_mask=None,
        temb=None,
        *args,
        **kwargs,
    ):
        bank = self.bank
        if not bank.enabled or encoder_hidden_states is not None or attention_mask is not None:
            return self.fallback(attn, hidden_states, encoder_hidden_states, attention_mask, temb)
        residual = hidden_states
        if attn.spatial_norm is not None:
            hidden_states = attn.spatial_norm(hidden_states, temb)
        ndim = hidden_states.ndim
        if ndim == 4:
            batch, channel, height, width = hidden_states.shape
            hidden_states = hidden_states.view(batch, channel, height * width).transpose(1, 2)
        batch, _, _ = hidden_states.shape
        if attn.group_norm is not None:
            hidden_states = attn.group_norm(hidden_states.transpose(1, 2)).transpose(1, 2)
        query = attn.to_q(hidden_states)
        key = attn.to_k(hidden_states)
        value = attn.to_v(hidden_states)
        head_dim = key.shape[-1] // attn.heads
        query = query.view(batch, -1, attn.heads, head_dim).transpose(1, 2)
        key = key.view(batch, -1, attn.heads, head_dim).transpose(1, 2)
        value = value.view(batch, -1, attn.heads, head_dim).transpose(1, 2)
        if attn.norm_q is not None:
            query = attn.norm_q(query)
        if attn.norm_k is not None:
            key = attn.norm_k(key)
        step = bank.calls.get(self.name, 0)
        bank.calls[self.name] = step + 1
        slot = (self.name, step)
        stride = max(1, (key.shape[2] + bank.token_limit - 1) // bank.token_limit)
        bank.pending[slot] = (key[:, :, ::stride].detach(), value[:, :, ::stride].detach())
        current = F.scaled_dot_product_attention(query, key, value, dropout_p=0.0, is_causal=False)
        history = [d[slot] for d in (bank.anchor, bank.previous) if slot in d]
        history = [
            kv for kv in history if kv[0].shape[:2] == key.shape[:2] and kv[0].shape[-1] == head_dim
        ]
        if history:
            memory_key = torch.cat([kv[0] for kv in history], dim=2)
            memory_value = torch.cat([kv[1] for kv in history], dim=2)
            remembered = F.scaled_dot_product_attention(
                query, memory_key, memory_value, dropout_p=0.0, is_causal=False
            )
            current = current.lerp(remembered, bank.weight)
        hidden_states = (
            current.transpose(1, 2).reshape(batch, -1, attn.heads * head_dim).to(query.dtype)
        )
        hidden_states = attn.to_out[0](hidden_states)
        hidden_states = attn.to_out[1](hidden_states)
        if ndim == 4:
            hidden_states = hidden_states.transpose(-1, -2).reshape(batch, channel, height, width)
        if attn.residual_connection:
            hidden_states = hidden_states + residual
        return hidden_states / attn.rescale_output_factor

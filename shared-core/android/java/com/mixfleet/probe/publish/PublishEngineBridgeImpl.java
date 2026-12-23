package com.mixfleet.probe.publish;

import com.mixfleet.probe.CoreBridge;

import org.json.JSONObject;

/**
 * Bridges the shared core's PublishEngine port (called from Rust inside
 * CoreBridge.publishRunTask on a worker thread) to the adapter selected by
 * {@link PublishCompositionRoot}.
 */
public final class PublishEngineBridgeImpl implements CoreBridge.PublishEngineBridge {
    private final PublishAdapter adapter;

    public PublishEngineBridgeImpl(PublishAdapter adapter) {
        this.adapter = adapter;
    }

    public PublishAdapter adapter() {
        return adapter;
    }

    @Override
    public String publish(String requestJson) {
        JSONObject outcome;
        try {
            outcome = adapter.publish(requestJson);
        } catch (Throwable t) {
            outcome = new JSONObject();
            try {
                outcome.put("status", "failed");
                outcome.put("returncode", -1);
                outcome.put("output", "adapter_exception: " + t);
                outcome.put("message", "adapter_exception");
            } catch (Exception ignored) {
            }
        }
        return outcome == null ? "{}" : outcome.toString();
    }
}
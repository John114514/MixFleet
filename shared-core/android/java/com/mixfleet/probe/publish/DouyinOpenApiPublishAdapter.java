package com.mixfleet.probe.publish;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Reserved official-API adapter for Douyin (抖音开放平台).
 *
 * It implements the exact same {@link PublishAdapter} port as the WebView
 * adapter and can be swapped in through {@link PublishCompositionRoot} without
 * any change to the shared core or its receipt state machine. Publishing via
 * the official OpenAPI needs an approved open-platform application (client key
 * / secret) and a user access token with video scopes; until those
 * credentials are configured it returns an actionable `openapi_not_configured`
 * outcome instead of pretending to publish.
 */
public final class DouyinOpenApiPublishAdapter implements PublishAdapter {
    public static final String TAG = "MixFleetPublish";
    public static final String ADAPTER_ID = "douyin-openapi";
    public static final String CODE_NOT_CONFIGURED = "openapi_not_configured";
    public static final String OUT_NOT_CONFIGURED =
            "openapi_not_configured: 抖音开放平台 OpenAPI 适配器尚未配置（需要开放平台应用凭证与用户授权）。" +
            "请改用 WebView 适配器，或完成开放平台接入后重试。";

    /** Optional credentials holder; null until an OpenAPI app is approved and configured. */
    private final JSONObject credentials;
    private volatile JSONObject lastDetail = new JSONObject();

    public DouyinOpenApiPublishAdapter() {
        this(null);
    }

    public DouyinOpenApiPublishAdapter(JSONObject credentials) {
        this.credentials = credentials;
    }

    @Override
    public String id() {
        return ADAPTER_ID;
    }

    @Override
    public String platform() {
        return DouyinWebAcl.PLATFORM;
    }

    private boolean configured() {
        if (credentials == null) return false;
        return !credentials.optString("client_key", "").isEmpty()
                && !credentials.optString("access_token", "").isEmpty();
    }

    @Override
    public JSONObject capabilities() {
        JSONObject c = new JSONObject();
        try {
            c.put("platform", DouyinWebAcl.PLATFORM);
            c.put("adapter", ADAPTER_ID);
            c.put("route", "openapi");
            c.put("login", "oauth");
            c.put("enabled", configured());
            JSONArray required = new JSONArray();
            required.put("client_key");
            required.put("client_secret");
            required.put("access_token");
            required.put("scope:video.create");
            c.put("required_credentials", required);
        } catch (Exception ignored) {
        }
        return c;
    }

    @Override
    public JSONObject login(JSONObject ctx) {
        JSONObject r = new JSONObject();
        try {
            r.put("status", "failed");
            r.put("message", OUT_NOT_CONFIGURED);
            r.put("timings", new JSONObject());
        } catch (Exception ignored) {
        }
        lastDetail = detail("login");
        return r;
    }

    @Override
    public JSONObject check(JSONObject ctx) {
        JSONObject r = new JSONObject();
        try {
            r.put("status", "error");
            r.put("message", OUT_NOT_CONFIGURED);
            r.put("timings", new JSONObject());
        } catch (Exception ignored) {
        }
        return r;
    }

    @Override
    public JSONObject publish(String requestJson) {
        JSONObject outcome = new JSONObject();
        try {
            outcome.put("status", "failed");
            outcome.put("returncode", -1);
            outcome.put("output", OUT_NOT_CONFIGURED);
            outcome.put("message", CODE_NOT_CONFIGURED);
        } catch (Exception ignored) {
        }
        lastDetail = detail("publish");
        return outcome;
    }

    private JSONObject detail(String flow) {
        JSONObject d = new JSONObject();
        try {
            d.put("adapter", ADAPTER_ID);
            d.put("platform", DouyinWebAcl.PLATFORM);
            d.put("flow", flow);
            d.put("configured", configured());
            d.put("code", CODE_NOT_CONFIGURED);
            d.put("wall_clock_ms", System.currentTimeMillis());
        } catch (Exception ignored) {
        }
        return d;
    }

    @Override
    public JSONObject lastDetail() {
        return lastDetail;
    }
}
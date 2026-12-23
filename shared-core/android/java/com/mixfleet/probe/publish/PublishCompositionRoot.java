package com.mixfleet.probe.publish;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Composition root for Android publish adapters: maps a platform key to a
 * factory. The core and the WebActivity only depend on this root + the
 * {@link PublishAdapter} port, so swapping the WebView adapter for the
 * reserved OpenAPI adapter is a single registration change.
 */
public final class PublishCompositionRoot {
    public interface AdapterFactory {
        PublishAdapter create(WebSession session, File artifactsDir);
    }

    private final LinkedHashMap<String, AdapterFactory> factories = new LinkedHashMap<>();

    private PublishCompositionRoot() {
    }

    /** Production wiring: douyin → on-device WebView adapter. */
    public static PublishCompositionRoot defaults() {
        PublishCompositionRoot root = new PublishCompositionRoot();
        root.register(DouyinWebAcl.PLATFORM, new AdapterFactory() {
            @Override
            public PublishAdapter create(WebSession session, File artifactsDir) {
                return new DouyinWebPublishAdapter(session, artifactsDir);
            }
        });
        return root;
    }

    /** Alternate wiring used to prove the OpenAPI adapter can be plugged into the same slot. */
    public static PublishCompositionRoot withOpenApiOverride(String platform) {
        PublishCompositionRoot root = defaults();
        root.register(platform, new AdapterFactory() {
            @Override
            public PublishAdapter create(WebSession session, File artifactsDir) {
                return new DouyinOpenApiPublishAdapter();
            }
        });
        return root;
    }

    public PublishCompositionRoot register(String platform, AdapterFactory factory) {
        factories.put(platform, factory);
        return this;
    }

    public PublishAdapter create(String platform, WebSession session, File artifactsDir) {
        AdapterFactory factory = factories.get(platform);
        if (factory == null) {
            throw new IllegalArgumentException("未注册发布适配器：platform=" + platform);
        }
        return factory.create(session, artifactsDir);
    }

    public java.util.Set<String> platforms() {
        return factories.keySet();
    }

    /** Diagnostics: which adapter backs each platform (session may be null to only read capabilities). */
    public JSONArray describe(File artifactsDir) {
        JSONArray arr = new JSONArray();
        for (Map.Entry<String, AdapterFactory> e : factories.entrySet()) {
            try {
                JSONObject row = new JSONObject();
                row.put("platform", e.getKey());
                PublishAdapter a = e.getValue().create(null, artifactsDir);
                row.put("adapter", a.id());
                row.put("capabilities", a.capabilities());
                arr.put(row);
            } catch (Exception ex) {
                JSONArray err = arr;
                try {
                    JSONObject row = new JSONObject();
                    row.put("platform", e.getKey());
                    row.put("error", String.valueOf(ex));
                    err.put(row);
                } catch (Exception ignored) {
                }
            }
        }
        return arr;
    }
}
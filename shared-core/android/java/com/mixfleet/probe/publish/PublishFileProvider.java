package com.mixfleet.probe.publish;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;

import java.io.File;
import java.io.FileNotFoundException;

/**
 * Minimal app-private ContentProvider so WebView's file chooser (isolated
 * renderer) can read the rendered video handed to the Douyin upload input.
 * Only files under this app's external files dir or internal files dir are served.
 */
public class PublishFileProvider extends ContentProvider {
    public static final String AUTHORITY = "com.mixfleet.probe.publishfile";

    public static Uri uriFor(File file) {
        return uriFor(AUTHORITY, file);
    }

    /** Authority derived from the running package (supports side-by-side test builds). */
    public static String authorityFor(Context context) {
        return context.getPackageName() + ".publishfile";
    }

    public static Uri uriFor(Context context, File file) {
        return uriFor(authorityFor(context), file);
    }

    private static Uri uriFor(String authority, File file) {
        return new Uri.Builder()
                .scheme("content")
                .authority(authority)
                .appendPath("file")
                .appendQueryParameter("path", file.getAbsolutePath())
                .build();
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    private File resolve(Uri uri) throws FileNotFoundException {
        String path = uri.getQueryParameter("path");
        if (path == null || path.isEmpty()) throw new FileNotFoundException("missing path");
        File file = new File(path);
        try {
            String canonical = file.getCanonicalPath();
            String ext = getContext().getExternalFilesDir(null).getCanonicalPath();
            String internal = getContext().getFilesDir().getCanonicalPath();
            if (!canonical.startsWith(ext + File.separator) && !canonical.startsWith(internal + File.separator)) {
                throw new FileNotFoundException("path outside app dirs");
            }
        } catch (java.io.IOException e) {
            throw new FileNotFoundException("bad path: " + e);
        }
        if (!file.exists() || !file.isFile()) throw new FileNotFoundException("missing file");
        return file;
    }

    @Override
    public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        File file = resolve(uri);
        return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public String getType(Uri uri) {
        String path = uri.getQueryParameter("path");
        if (path != null && path.toLowerCase().endsWith(".webm")) return "video/webm";
        if (path != null && path.toLowerCase().endsWith(".mov")) return "video/quicktime";
        return "video/mp4";
    }

    @Override
    public Cursor query(Uri uri, String[] projection, String selection, String[] selectionArgs, String sortOrder) {
        return null;
    }

    @Override
    public Uri insert(Uri uri, ContentValues values) {
        return null;
    }

    @Override
    public int delete(Uri uri, String selection, String[] selectionArgs) {
        return 0;
    }

    @Override
    public int update(Uri uri, ContentValues values, String selection, String[] selectionArgs) {
        return 0;
    }
}
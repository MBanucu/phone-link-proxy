package org.phonelink.capture;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/**
 * The raw accessibility events, and a writer thread that keeps them off the
 * accessibility thread.
 *
 * <p>A burst is the events between two captures: {@link #add} appends to it,
 * {@link #capture} closes it. Only the event that ends a burst caused the
 * capture, so it is the one row that names the capture number; the rest of the
 * burst says {@code coalesced} because the debounce folded them into the same
 * screen. Repeated identical events — a scroll storm, a text field updating a
 * character at a time — are one row with {@code repeat} set, and the row's
 * stamps are the last event it stands for.
 *
 * <p>Nothing here blocks the caller for longer than a short lock: the file is
 * written by a thread of its own, from a bounded queue. A burst that would
 * overflow the queue is dropped and counted in {@link #dropped()}, and the
 * pending burst has its own cap so a screen that never goes quiet cannot grow
 * it without limit.
 *
 * <p>Plain JDK on purpose: {@code tests/capture.test.sh} exercises the row
 * format and the coalescing without a phone or the Android SDK.
 */
final class EventLog implements AutoCloseable {

    /**
     * The columns, in order. The two clocks are deliberately both here:
     * {@code device_ns} is the receipt on {@code elapsedRealtimeNanos()} (which
     * counts through deep sleep, like the captures and the video) and
     * {@code event_time_ms} is {@code AccessibilityEvent.getEventTime()} on
     * the uptime clock (which stops in deep sleep).
     */
    static final String HEADER =
            "device_ns,event_time_ms,type,package,class,content_change_types,"
                    + "window_id,repeat,capture\n";

    /** An event the debounce folded into a later capture, without causing it. */
    static final String COALESCED = "coalesced";

    private static final int DEFAULT_MAX_PENDING = 256;
    private static final int DEFAULT_MAX_BATCHES = 32;

    private final File file;
    private final int maxPending;
    private final int maxBatches;
    private final ArrayDeque<Row> pending = new ArrayDeque<>();
    private final ArrayDeque<List<Row>> batches = new ArrayDeque<>();
    private final Object lock = new Object();
    private final Thread writer;

    private long dropped;
    private boolean busy;
    private boolean closed;
    private IOException failure;

    EventLog(File file) {
        this(file, DEFAULT_MAX_PENDING, DEFAULT_MAX_BATCHES);
    }

    EventLog(File file, int maxPending, int maxBatches) {
        this.file = file;
        this.maxPending = Math.max(1, maxPending);
        this.maxBatches = Math.max(1, maxBatches);
        writer = new Thread(this::writeLoop, "capture-events");
        writer.setDaemon(true);
        writer.start();
    }

    /**
     * Note one received event. The stamps of a repeated row are advanced to
     * this event, so the row is the last receipt of the run it stands for.
     */
    void add(long deviceNs, long eventTimeMs, String type, String pkg, String cls,
            int contentChangeTypes, int windowId) {
        Row row = new Row(deviceNs, eventTimeMs, clean(type), clean(pkg), clean(cls),
                contentChangeTypes, windowId);
        synchronized (lock) {
            if (closed) {
                return;
            }
            Row last = pending.peekLast();
            if (last != null && last.sameFingerprint(row)) {
                last.deviceNs = deviceNs;
                last.eventTimeMs = eventTimeMs;
                last.repeat++;
                return;
            }
            if (pending.size() >= maxPending) {
                pending.removeFirst();
                dropped++;
            }
            pending.addLast(row);
        }
    }

    /**
     * Close the burst that capture {@code index} was read from. The event that
     * ended the burst names {@code index}; every earlier one in it is
     * {@code coalesced}. A capture the screen did not cause (a request, the
     * watch bracket) folds the burst instead of claiming it.
     */
    void capture(int index, boolean causedByEvent) {
        synchronized (lock) {
            if (closed || pending.isEmpty()) {
                return;
            }
            List<Row> batch = new ArrayList<>(pending);
            pending.clear();
            int last = batch.size() - 1;
            for (int i = 0; i <= last; i++) {
                Row row = batch.get(i);
                row.capture = causedByEvent && i == last
                        ? Integer.toString(index) : COALESCED;
            }
            enqueue(batch);
            lock.notifyAll();
        }
    }

    /** Write whatever is still pending, marking it {@code coalesced}. */
    void flushPending() {
        synchronized (lock) {
            if (closed || pending.isEmpty()) {
                return;
            }
            List<Row> batch = new ArrayList<>(pending);
            pending.clear();
            for (Row row : batch) {
                row.capture = COALESCED;
            }
            enqueue(batch);
            lock.notifyAll();
        }
    }

    /** Wait until the writer has written every queued row, or the time is up. */
    boolean flush(long timeoutMs) {
        long deadline = System.nanoTime() + Math.max(1, timeoutMs) * 1_000_000L;
        synchronized (lock) {
            while (busy || !batches.isEmpty()) {
                long left = deadline - System.nanoTime();
                if (left <= 0) {
                    return false;
                }
                try {
                    lock.wait(Math.max(1, left / 1_000_000L));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return false;
                }
            }
            return true;
        }
    }

    /** Events and bursts the caps threw away instead of blocking. */
    long dropped() {
        synchronized (lock) {
            return dropped;
        }
    }

    /** The last write failure, or null; the counter is not lost with the log. */
    IOException failure() {
        synchronized (lock) {
            return failure;
        }
    }

    @Override
    public void close() {
        flushPending();
        flush(2_000);
        synchronized (lock) {
            closed = true;
            lock.notifyAll();
        }
        try {
            writer.join(2_000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    //
    // The writer: one thread, batches in file order, the file reopened per
    // batch because the harness removes the capture directory between runs and
    // an already-open stream would keep writing to the deleted inode.

    private void enqueue(List<Row> batch) {
        if (batches.size() >= maxBatches) {
            List<Row> droppedBatch = batches.removeFirst();
            dropped += droppedBatch.size();
        }
        batches.addLast(batch);
    }

    private void writeLoop() {
        while (true) {
            List<Row> batch;
            synchronized (lock) {
                while (!closed && batches.isEmpty()) {
                    try {
                        lock.wait();
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        return;
                    }
                }
                if (batches.isEmpty()) {
                    return;
                }
                batch = batches.removeFirst();
                busy = true;
            }
            try {
                write(batch);
            } catch (IOException e) {
                synchronized (lock) {
                    failure = e;
                }
            } finally {
                synchronized (lock) {
                    busy = false;
                    lock.notifyAll();
                }
            }
        }
    }

    private void write(List<Row> batch) throws IOException {
        File parent = file.getParentFile();
        if (parent != null && !parent.exists() && !parent.mkdirs() && !parent.exists()) {
            throw new IOException("cannot make " + parent);
        }
        boolean header = file.length() == 0;
        try (Writer out = new OutputStreamWriter(new FileOutputStream(file, true),
                StandardCharsets.UTF_8)) {
            if (header) {
                out.write(HEADER);
            }
            for (Row row : batch) {
                out.write(row.csv());
            }
        }
    }

    /** One event, or a run of identical ones, as a CSV row. */
    private static final class Row {
        long deviceNs;
        long eventTimeMs;
        final String type;
        final String pkg;
        final String cls;
        final int contentChangeTypes;
        final int windowId;
        int repeat = 1;
        String capture = "";

        Row(long deviceNs, long eventTimeMs, String type, String pkg, String cls,
                int contentChangeTypes, int windowId) {
            this.deviceNs = deviceNs;
            this.eventTimeMs = eventTimeMs;
            this.type = type;
            this.pkg = pkg;
            this.cls = cls;
            this.contentChangeTypes = contentChangeTypes;
            this.windowId = windowId;
        }

        boolean sameFingerprint(Row other) {
            return type.equals(other.type)
                    && pkg.equals(other.pkg)
                    && cls.equals(other.cls)
                    && contentChangeTypes == other.contentChangeTypes
                    && windowId == other.windowId;
        }

        String csv() {
            return String.format(Locale.ROOT, "%d,%d,%s,%s,%s,%d,%d,%d,%s%n",
                    deviceNs, eventTimeMs, type, pkg, cls, contentChangeTypes,
                    windowId, repeat, capture);
        }
    }

    /** Keeps one row on one line: the harness splits this file on commas. */
    private static String clean(String value) {
        if (value == null) {
            return "";
        }
        StringBuilder out = new StringBuilder(value.length());
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == ',' || c == '"' || c == '\n' || c == '\r') {
                out.append(' ');
            } else {
                out.append(c);
            }
        }
        return out.toString();
    }
}

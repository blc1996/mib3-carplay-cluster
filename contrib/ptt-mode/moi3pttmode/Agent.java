// SPDX-License-Identifier: GPL-3.0-or-later
package moi3pttmode;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.lang.instrument.Instrumentation;
import java.lang.reflect.Array;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.TimeUnit;

/**
 * RAM-only PTT-to-DrivingMode agent v1 for VW MIB3 LG (MOI3).
 *
 * Verified on 2024 US-spec Golf Mk8 GTI SE (5H0035877D, HW H67, SW 1990):
 *   - Steering-wheel Voice button (PTT): DSIKeyPanelListener[0].updateKey2(mid=22)
 *     a0=4 (MFL), a1=50 (PTT), a2=state (1=down, 0=up, 3=long, 4=ultra-long), a4=1 (valid)
 *   - Short-press (< 600 ms): swallowed (no native VW voice popup/tone/duck), cycles
 *     Driving Mode via CarDrivingModeAPI$Requests.setCurrentProfile:
 *     Comfort (1) -> Sport (3) -> Custom (7) -> Eco (5) -> Comfort (1)
 *   - Long-press (>= 600 ms): triggers CarPlay Siri via DSICarplay2.requestSIRIAction(0 -> 1),
 *     and sends requestSIRIAction(2) on release.
 *   - While Siri or native speech is active (DSICarplay2Listener.updateMode AppStateID=3,
 *     owner=2 or 1): passes PTT straight through so short-press cancels Siri normally.
 *   - Honors /data/moi3-modcenter/safemode and USB mib3shim.disable kill-switch dynamically.
 *   - Never redefines classes or modifies OEM files.
 */
public final class Agent {
    private static final int MAX_LOG_LINES = 1000;
    private static final long MAX_LOG_BYTES = 128L * 1024L;
    private static final long STARTUP_WAIT_MAX_MS = 60000L;
    private static final long LONG_PRESS_MS = 600L;
    private static final long CYCLE_DEBOUNCE_MS = 350L;
    private static final long SIRI_STEP_MS = 20L;

    private static final int KEY_PANEL_INST = 0;
    private static final int KP_MID_UPDATE_KEY2 = 22;
    private static final int KP_KBD_MFL = 4;
    private static final int KP_KEY_PTT = 50;
    private static final int KP_VALID = 1;
    private static final int KP_STATE_UP = 0;
    private static final int KP_STATE_DOWN = 1;
    private static final int KP_STATE_LONG = 3;
    private static final int KP_STATE_ULTRA_LONG = 4;

    private static final int CP2_INST = 0;
    private static final int CP2_MID_UPDATE_MODE = 33;
    private static final int CP2_APPSTATE_SPEECH = 3;
    private static final int CP2_OWNER_NATIVE_SPEECH = 1;
    private static final int CP2_OWNER_SIRI = 2;

    private static final int FPA_ATTR_CURRENT_PROFILE = 0;
    private static final int FPA_ATTR_DRIVING_PROFILES = 3;
    private static final int[] FALLBACK_PROFILES = new int[] { 5, 1, 3, 7 };

    private static final String FPA_API = "de.vw.mib.asl.clientapi.car.fpa.CarDrivingModeAPI";
    private static final String KEYPANEL_LISTENER = "org.dsi.ifc.keypanel.DSIKeyPanelListener";
    private static final String CARPLAY2_LISTENER = "org.dsi.ifc.carplay2.DSICarplay2Listener";
    private static final String CARPLAY2_SERVICE = "org.dsi.ifc.carplay2.DSICarplay2";
    private static final String DSI_INTERCEPTOR = "de.vw.mib.asl.framework.api.dsiproxy.DSIProxyInterceptor";
    private static final String DSI_UTILS = "de.vw.mib.asl.framework.internal.framework.dsi.util.Utils";
    private static final String SAFEMODE_FILE = "/data/moi3-modcenter/safemode";

    private static final List<Object> KEEP_ALIVE = new ArrayList<Object>();
    private static volatile boolean started = false;

    private final Instrumentation inst;
    private final File logFile;
    private final Object logLock = new Object();
    private PrintWriter logWriter;
    private int logLines = 0;
    private long logBytes = 0;
    private boolean logCapped = false;

    private final ScheduledExecutorService worker;
    private final Object pressLock = new Object();
    private boolean pressActive = false;
    private boolean passThroughCurrentPress = false;
    private boolean longTriggered = false;
    private long pressSeq = 0L;
    private long lastCycleMs = 0L;

    private volatile boolean siriActive = false;
    private volatile boolean nativeSpeechActive = false;
    private volatile int lastKnownProfile = 1;

    private volatile Object bundleContext;
    private volatile Object fpaApi;
    private volatile Object fpaAttrs;
    private Class<?> fpaResponseCls;
    private Object fpaResponseProxy;

    private Method utilsGetTypeIndex;
    private Method utilsGetListenerMethodName;

    private Agent(Instrumentation inst, File dir) {
        this.inst = inst;
        this.logFile = new File(dir, "ptt_mode.log");
        this.worker = Executors.newSingleThreadScheduledExecutor(new ThreadFactory() {
            public Thread newThread(Runnable r) {
                Thread t = new Thread(r, "moi3-ptt-worker");
                t.setDaemon(true);
                t.setPriority(Thread.NORM_PRIORITY);
                return t;
            }
        });
    }

    public static void agentmain(String args, Instrumentation inst) {
        if (started) {
            return;
        }
        started = true;
        String dirPath = "/data/moi3-modcenter/agent";
        if (args != null && args.length() > 0) {
            String[] parts = args.split("\\|");
            if (parts.length >= 2 && parts[1].length() > 0) {
                dirPath = parts[1];
            }
        }
        final Agent agent = new Agent(inst, new File(dirPath));
        Thread t = new Thread(new Runnable() {
            public void run() {
                agent.runAgent();
            }
        }, "moi3-ptt-mode");
        t.setDaemon(true);
        t.setPriority(Thread.MIN_PRIORITY);
        t.start();
    }

    private static long nowMs() {
        return System.nanoTime() / 1000000L;
    }

    private void openLog() {
        try {
            File parent = logFile.getParentFile();
            if (parent != null && !parent.exists()) {
                parent.mkdirs();
            }
            logWriter = new PrintWriter(
                new OutputStreamWriter(new FileOutputStream(logFile, false), "UTF-8"),
                true
            );
        } catch (Throwable ignored) {
            logWriter = null;
        }
    }

    private void log(String msg) {
        synchronized (logLock) {
            if (logWriter == null || logCapped) {
                return;
            }
            String ts = new SimpleDateFormat("HH:mm:ss.SSS", Locale.US).format(new Date());
            String line = ts + " " + msg;
            int estBytes = line.length() + 1;
            if (logLines >= MAX_LOG_LINES || (logBytes + estBytes) > MAX_LOG_BYTES) {
                logWriter.println(ts + " [log cap reached]");
                logWriter.flush();
                logCapped = true;
                return;
            }
            logWriter.println(line);
            logLines++;
            logBytes += estBytes;
        }
    }

    private static String errStr(Throwable t) {
        if (t == null) {
            return "null";
        }
        Throwable cause = t.getCause();
        String base = t.getClass().getName() + (t.getMessage() != null ? ": " + t.getMessage() : "");
        if (cause != null && cause != t) {
            base += " causedBy=" + cause.getClass().getName() + (cause.getMessage() != null ? ": " + cause.getMessage() : "");
        }
        return base;
    }

    private boolean isKillSwitchActive() {
        try {
            if (new File(SAFEMODE_FILE).exists()) {
                return true;
            }
            for (int port = 1; port <= 8; port++) {
                if (new File("/tmp/USB/PORT" + port + "/PART1/mib3shim.disable").exists()) {
                    return true;
                }
            }
        } catch (Throwable ignored) {
            // fail open to pass-through safety on read errors? keep running normally
        }
        return false;
    }

    private void runAgent() {
        openLog();
        try {
            log("PTT-to-DrivingMode agent v1 (RAM-only)");
            log("jvm=" + System.getProperty("java.version"));

            Object bc = null;
            Object registry = null;
            Object fpa = null;
            Object attrs = null;
            Object dsiProxy = null;
            Class<?> fpaApiCls = null;
            Class<?> fpaListenerCls = null;
            Class<?> fpaRespCls = null;

            long waitStart = nowMs();
            while (nowMs() - waitStart < STARTUP_WAIT_MAX_MS) {
                if (bc == null) {
                    bc = findBundleContext();
                }
                if (bc != null && registry == null) {
                    registry = findAslRegistry(bc);
                }
                if (bc != null && registry != null) {
                    if (fpaApiCls == null) {
                        fpaApiCls = findLoadedClass(FPA_API);
                    }
                    if (fpaApiCls != null && fpa == null) {
                        try {
                            fpa = invokeMethod(registry, "getAPI",
                                new Class<?>[] { Class.class, int.class },
                                fpaApiCls, Integer.valueOf(0));
                        } catch (Throwable ignored) {
                            fpa = null;
                        }
                    }
                    if (fpa != null && attrs == null) {
                        try {
                            attrs = invokeMethod(fpa, "attributes", new Class<?>[0]);
                        } catch (Throwable ignored) {
                            attrs = null;
                        }
                    }
                    if (fpaListenerCls == null && fpaApiCls != null) {
                        fpaListenerCls = loadNestedClass(fpaApiCls, "$Listener");
                    }
                    if (fpaRespCls == null && fpaApiCls != null) {
                        fpaRespCls = loadNestedClass(fpaApiCls, "$Response");
                    }
                }
                if (dsiProxy == null) {
                    dsiProxy = findDsiProxy();
                }
                if (bc != null && fpa != null && attrs != null
                    && fpaListenerCls != null && fpaRespCls != null && dsiProxy != null) {
                    break;
                }
                Thread.sleep(1000L);
            }

            if (bc == null || fpa == null || attrs == null
                || fpaListenerCls == null || fpaRespCls == null || dsiProxy == null) {
                log("init FAILED: bc=" + (bc != null) + " fpa=" + (fpa != null)
                    + " attrs=" + (attrs != null) + " fpaL=" + (fpaListenerCls != null)
                    + " fpaR=" + (fpaRespCls != null) + " dsiProxy=" + (dsiProxy != null));
                return;
            }

            this.bundleContext = bc;
            this.fpaApi = fpa;
            this.fpaAttrs = attrs;
            this.fpaResponseCls = fpaRespCls;

            // Subscribe to CarDrivingModeAPI attributes 0 (CurrentProfile) & 3 (DrivingProfiles)
            this.fpaResponseProxy = createFpaResponseProxy(fpaRespCls);
            KEEP_ALIVE.add(fpaResponseProxy);
            Object fpaListenerProxy = createFpaListenerProxy(fpaListenerCls);
            KEEP_ALIVE.add(fpaListenerProxy);
            subscribeFpaAttr(attrs, fpaListenerCls, fpaListenerProxy, FPA_ATTR_CURRENT_PROFILE, "CurrentProfile");
            subscribeFpaAttr(attrs, fpaListenerCls, fpaListenerProxy, FPA_ATTR_DRIVING_PROFILES, "DrivingProfiles");

            // Read initial driving mode state
            try {
                Object valid = invokeMethod(attrs, "isCurrentProfileValid", new Class<?>[0]);
                Object cur = invokeMethod(attrs, "getCurrentProfile", new Class<?>[0]);
                if (Boolean.TRUE.equals(valid) && cur instanceof Number) {
                    lastKnownProfile = ((Number) cur).intValue();
                }
                log("init currentProfile=" + cur + " (valid=" + valid + ")");
            } catch (Throwable t) {
                log("init currentProfile read err: " + errStr(t));
            }
            log("init profiles=" + readAvailableProfiles());

            // Resolve DSIProxyInterceptor & DSIUtils from DSIServiceLocator
            Class<?> interceptorIface = resolveInterceptorInterface(dsiProxy);
            if (interceptorIface == null || !interceptorIface.isInterface()) {
                log("init FAILED: DSIProxyInterceptor interface not resolved");
                return;
            }
            Class<?> utilsCls = resolveDsiUtils(dsiProxy);
            if (utilsCls != null) {
                initUtilsMethods(utilsCls);
            }

            // Hook DSICarplay2Listener[0] (100% pass-through) to track Siri & native speech state
            Class<?> cp2Listener = findLoadedClass(CARPLAY2_LISTENER);
            if (cp2Listener != null && cp2Listener.isInterface()) {
                installCarplay2StateObserver(dsiProxy, interceptorIface, cp2Listener);
            } else {
                log("warn: DSICarplay2Listener not loaded; Siri state tracking unavailable");
            }

            // Hook DSIKeyPanelListener[0] to intercept steering-wheel PTT (a0=4, a1=50, a4=1)
            Class<?> kpListener = findLoadedClass(KEYPANEL_LISTENER);
            if (kpListener == null || !kpListener.isInterface()) {
                log("init FAILED: DSIKeyPanelListener not loaded");
                return;
            }
            installKeyPanelInterceptor(dsiProxy, interceptorIface, kpListener);

            log("armed; short-press PTT cycles driving modes, long-press triggers Siri");
        } catch (Throwable t) {
            log("fatal: " + errStr(t));
        }
    }

    private void subscribeFpaAttr(Object attrs, Class<?> listenerCls, Object proxy, int attrId, String name) {
        try {
            invokeMethod(attrs, "subscribe",
                new Class<?>[] { listenerCls, int.class },
                proxy, Integer.valueOf(attrId));
            log("subscribed FPA attrId=" + attrId + " (" + name + ")");
        } catch (Throwable t) {
            log("subscribe FPA attrId=" + attrId + " (" + name + ") err: " + errStr(t));
        }
    }

    private void installCarplay2StateObserver(Object dsiProxy, Class<?> interceptorIface, Class<?> cp2ListenerCls) throws Exception {
        final int typeIdx = resolveTypeIndex(cp2ListenerCls);
        Object proxy = Proxy.newProxyInstance(
            interceptorIface.getClassLoader(),
            new Class<?>[] { interceptorIface },
            new InvocationHandler() {
                public Object invoke(Object p, Method method, Object[] args) {
                    String mn = method.getName();
                    if ("toString".equals(mn)) return "Moi3PttModeCP2Observer";
                    if ("hashCode".equals(mn)) return Integer.valueOf(System.identityHashCode(p));
                    if ("equals".equals(mn)) return Boolean.valueOf(args != null && args.length == 1 && p == args[0]);
                    if ("before".equals(mn)) {
                        try {
                            int instId = (args != null && args.length >= 2 && args[1] instanceof Number)
                                ? ((Number) args[1]).intValue() : -1;
                            int mid = (args != null && args.length >= 3 && args[2] instanceof Number)
                                ? ((Number) args[2]).intValue() : -1;
                            if (instId == CP2_INST && isListenerMethod(typeIdx, mid, CP2_MID_UPDATE_MODE, "updateMode")) {
                                Object[] callArgs = (args.length >= 4 && args[3] instanceof Object[])
                                    ? (Object[]) args[3] : null;
                                if (callArgs != null && callArgs.length >= 2 && callArgs[1] != null && callArgs[1].getClass().isArray()) {
                                    updateSpeechState(callArgs[1]);
                                }
                            }
                        } catch (Throwable ignored) {
                            // Never throw or block CarPlay events
                        }
                        return Boolean.TRUE;
                    }
                    return null;
                }
            }
        );
        KEEP_ALIVE.add(proxy);
        invokeMethod(dsiProxy, "addListenerInterceptor",
            new Class<?>[] { Class.class, int.class, interceptorIface },
            cp2ListenerCls, Integer.valueOf(CP2_INST), proxy);
        log("hooked DSICarplay2Listener[" + CP2_INST + "] typeIdx=" + typeIdx + " (pass-through observer)");
    }

    private void updateSpeechState(Object appStatesArr) {
        int len = Array.getLength(appStatesArr);
        for (int i = 0; i < len; i++) {
            Object st = Array.get(appStatesArr, i);
            if (st == null) continue;
            try {
                Object idObj = invokeMethod(st, "getAppStateID", new Class<?>[0]);
                if (idObj instanceof Number && ((Number) idObj).intValue() == CP2_APPSTATE_SPEECH) {
                    Object ownerObj = invokeMethod(st, "getOwner", new Class<?>[0]);
                    int owner = (ownerObj instanceof Number) ? ((Number) ownerObj).intValue() : 0;
                    boolean newSiri = (owner == CP2_OWNER_SIRI);
                    boolean newNative = (owner == CP2_OWNER_NATIVE_SPEECH);
                    if (newSiri != siriActive || newNative != nativeSpeechActive) {
                        siriActive = newSiri;
                        nativeSpeechActive = newNative;
                        log("speechState: owner=" + owner + " siriActive=" + newSiri + " nativeActive=" + newNative);
                    }
                    break;
                }
            } catch (Throwable ignored) {
                // skip element
            }
        }
    }

    private void installKeyPanelInterceptor(Object dsiProxy, Class<?> interceptorIface, Class<?> kpListenerCls) throws Exception {
        final int typeIdx = resolveTypeIndex(kpListenerCls);
        Object proxy = Proxy.newProxyInstance(
            interceptorIface.getClassLoader(),
            new Class<?>[] { interceptorIface },
            new InvocationHandler() {
                public Object invoke(Object p, Method method, Object[] args) {
                    String mn = method.getName();
                    if ("toString".equals(mn)) return "Moi3PttModeKPInterceptor";
                    if ("hashCode".equals(mn)) return Integer.valueOf(System.identityHashCode(p));
                    if ("equals".equals(mn)) return Boolean.valueOf(args != null && args.length == 1 && p == args[0]);
                    if ("before".equals(mn)) {
                        try {
                            return handleKeyPanelBefore(typeIdx, args);
                        } catch (Throwable t) {
                            log("KP before err (fail-open pass-through): " + errStr(t));
                            return Boolean.TRUE;
                        }
                    }
                    return null;
                }
            }
        );
        KEEP_ALIVE.add(proxy);
        invokeMethod(dsiProxy, "addListenerInterceptor",
            new Class<?>[] { Class.class, int.class, interceptorIface },
            kpListenerCls, Integer.valueOf(KEY_PANEL_INST), proxy);
        log("hooked DSIKeyPanelListener[" + KEY_PANEL_INST + "] typeIdx=" + typeIdx);
    }

    private Boolean handleKeyPanelBefore(int typeIdx, Object[] args) {
        if (args == null || args.length < 4) return Boolean.TRUE;
        int instId = (args[1] instanceof Number) ? ((Number) args[1]).intValue() : -1;
        if (instId != KEY_PANEL_INST) return Boolean.TRUE;
        int mid = (args[2] instanceof Number) ? ((Number) args[2]).intValue() : -1;
        if (!isListenerMethod(typeIdx, mid, KP_MID_UPDATE_KEY2, "updateKey2")) return Boolean.TRUE;
        if (!(args[3] instanceof Object[])) return Boolean.TRUE;
        Object[] callArgs = (Object[]) args[3];
        if (callArgs.length < 5) return Boolean.TRUE;

        int kbd = toInt(callArgs[0], -1);
        int keyId = toInt(callArgs[1], -1);
        int keyState = toInt(callArgs[2], -1);
        int valid = toInt(callArgs[4], -1);
        if (kbd != KP_KBD_MFL || keyId != KP_KEY_PTT || valid != KP_VALID) {
            return Boolean.TRUE;
        }

        if (keyState == KP_STATE_DOWN) {
            String passReason = null;
            if (isKillSwitchActive()) {
                passReason = "kill-switch";
            } else if (siriActive) {
                passReason = "siriActive";
            } else if (nativeSpeechActive) {
                passReason = "nativeSpeechActive";
            } else if (fpaApi == null) {
                passReason = "fpaNull";
            }
            if (passReason != null) {
                synchronized (pressLock) {
                    passThroughCurrentPress = true;
                    pressActive = false;
                }
                log("PTT down pass-through (" + passReason + ")");
                return Boolean.TRUE;
            }
            final long seq;
            synchronized (pressLock) {
                pressActive = true;
                passThroughCurrentPress = false;
                longTriggered = false;
                seq = ++pressSeq;
            }
            worker.schedule(new Runnable() {
                public void run() {
                    onLongPressTimer(seq);
                }
            }, LONG_PRESS_MS, TimeUnit.MILLISECONDS);
            return Boolean.FALSE;
        }

        if (keyState == KP_STATE_LONG || keyState == KP_STATE_ULTRA_LONG) {
            boolean needTrigger = false;
            synchronized (pressLock) {
                if (passThroughCurrentPress || !pressActive) {
                    return Boolean.TRUE;
                }
                if (!longTriggered) {
                    longTriggered = true;
                    needTrigger = true;
                }
            }
            if (needTrigger) {
                worker.execute(new Runnable() {
                    public void run() {
                        triggerSiriPress("keyState=" + keyState);
                    }
                });
            }
            return Boolean.FALSE;
        }

        if (keyState == KP_STATE_UP) {
            final boolean wasLong;
            synchronized (pressLock) {
                if (passThroughCurrentPress) {
                    passThroughCurrentPress = false;
                    pressActive = false;
                    return Boolean.TRUE;
                }
                if (!pressActive) {
                    return Boolean.TRUE;
                }
                pressActive = false;
                wasLong = longTriggered;
                pressSeq++;
            }
            worker.execute(new Runnable() {
                public void run() {
                    if (wasLong) {
                        sendSiriAction(2);
                        log("PTT long-press released -> requestSIRIAction(2)");
                    } else {
                        cycleDrivingMode();
                    }
                }
            });
            return Boolean.FALSE;
        }

        // Any other unexpected keyState on PTT
        synchronized (pressLock) {
            if (pressActive && !passThroughCurrentPress) {
                return Boolean.FALSE;
            }
        }
        return Boolean.TRUE;
    }

    private void onLongPressTimer(long seq) {
        synchronized (pressLock) {
            if (!pressActive || pressSeq != seq || longTriggered) {
                return;
            }
            longTriggered = true;
        }
        triggerSiriPress("timer=" + LONG_PRESS_MS + "ms");
    }

    private void triggerSiriPress(String reason) {
        boolean ok0 = sendSiriAction(0);
        try {
            Thread.sleep(SIRI_STEP_MS);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
        boolean ok1 = sendSiriAction(1);
        log("PTT long-press (" + reason + ") -> requestSIRIAction(0=" + ok0 + ", 1=" + ok1 + ")");
    }

    private boolean sendSiriAction(int action) {
        try {
            Object cp2 = getCarplay2Service();
            if (cp2 == null) {
                log("requestSIRIAction(" + action + ") skipped: DSICarplay2 service=<null>");
                return false;
            }
            invokeMethod(cp2, "requestSIRIAction", new Class<?>[] { int.class }, Integer.valueOf(action));
            return true;
        } catch (Throwable t) {
            log("requestSIRIAction(" + action + ") err: " + errStr(t));
            return false;
        }
    }

    private Object getCarplay2Service() {
        Object bc = this.bundleContext;
        if (bc == null) return null;
        try {
            Object ref = invokeMethod(bc, "getServiceReference", new Class<?>[] { String.class }, CARPLAY2_SERVICE);
            if (ref == null) return null;
            Method[] methods = bc.getClass().getMethods();
            for (int i = 0; i < methods.length; i++) {
                Method m = methods[i];
                if (!"getService".equals(m.getName())) continue;
                Class<?>[] p = m.getParameterTypes();
                if (p.length == 1 && p[0].isAssignableFrom(ref.getClass())) {
                    m.setAccessible(true);
                    return m.invoke(bc, ref);
                }
            }
        } catch (Throwable t) {
            log("getCarplay2Service err: " + errStr(t));
        }
        return null;
    }

    private void cycleDrivingMode() {
        long now = nowMs();
        synchronized (pressLock) {
            if (lastCycleMs > 0L && (now - lastCycleMs) < CYCLE_DEBOUNCE_MS) {
                log("PTT short-press debounced");
                return;
            }
            lastCycleMs = now;
        }
        try {
            Object api = this.fpaApi;
            Object attrs = this.fpaAttrs;
            if (api == null || attrs == null) {
                log("cycleDrivingMode skipped: FPA API not ready");
                return;
            }
            int cur = lastKnownProfile;
            try {
                Object valid = invokeMethod(attrs, "isCurrentProfileValid", new Class<?>[0]);
                Object curObj = invokeMethod(attrs, "getCurrentProfile", new Class<?>[0]);
                if (Boolean.TRUE.equals(valid) && curObj instanceof Number) {
                    cur = ((Number) curObj).intValue();
                    lastKnownProfile = cur;
                }
            } catch (Throwable ignored) {
                // fallback to lastKnownProfile
            }

            List<Integer> profiles = readAvailableProfiles();
            int idx = profiles.indexOf(Integer.valueOf(cur));
            int next = (idx >= 0) ? profiles.get((idx + 1) % profiles.size()).intValue() : profiles.get(0).intValue();

            Object reqs = invokeMethod(api, "requests", new Class<?>[0]);
            invokeMethod(reqs, "setCurrentProfile",
                new Class<?>[] { fpaResponseCls, int.class },
                fpaResponseProxy, Integer.valueOf(next));
            log("PTT short-press: profile " + cur + " -> " + next + " (list=" + profiles + ")");
        } catch (Throwable t) {
            log("cycleDrivingMode err: " + errStr(t));
        }
    }

    private List<Integer> readAvailableProfiles() {
        List<Integer> out = new ArrayList<Integer>();
        try {
            Object attrs = this.fpaAttrs;
            if (attrs != null) {
                Object profilesObj = invokeMethod(attrs, "getDrivingProfiles", new Class<?>[0]);
                List<Object> items = extractListLikeItems(profilesObj, 16);
                if (items != null) {
                    for (int i = 0; i < items.size(); i++) {
                        Object item = items.get(i);
                        if (item == null) continue;
                        try {
                            Object avail = invokeMethod(item, "getProfileAvailable", new Class<?>[0]);
                            Object pid = invokeMethod(item, "getProfileId", new Class<?>[0]);
                            if (Boolean.TRUE.equals(avail) && pid instanceof Number) {
                                out.add(Integer.valueOf(((Number) pid).intValue()));
                            }
                        } catch (Throwable ignored) {
                            // skip entry
                        }
                    }
                }
            }
        } catch (Throwable ignored) {
            // use fallback below
        }
        if (out.isEmpty()) {
            for (int i = 0; i < FALLBACK_PROFILES.length; i++) {
                out.add(Integer.valueOf(FALLBACK_PROFILES[i]));
            }
        }
        return out;
    }

    private Object createFpaListenerProxy(Class<?> iface) {
        return Proxy.newProxyInstance(
            iface.getClassLoader(),
            new Class<?>[] { iface },
            new InvocationHandler() {
                public Object invoke(Object proxy, Method method, Object[] args) {
                    String mn = method.getName();
                    if ("toString".equals(mn)) return "Moi3PttModeFPAListener";
                    if ("hashCode".equals(mn)) return Integer.valueOf(System.identityHashCode(proxy));
                    if ("equals".equals(mn)) return Boolean.valueOf(args != null && args.length == 1 && proxy == args[0]);
                    if ("updateCurrentProfile".equals(mn) && args != null && args.length >= 2) {
                        boolean valid = Boolean.TRUE.equals(args[0]);
                        int id = toInt(args[1], -1);
                        if (valid && id >= 0) {
                            lastKnownProfile = id;
                        }
                        log("FPA updateCurrentProfile(valid=" + valid + ", id=" + id + ")");
                    }
                    return defaultReturnValue(method.getReturnType());
                }
            }
        );
    }

    private Object createFpaResponseProxy(Class<?> iface) {
        return Proxy.newProxyInstance(
            iface.getClassLoader(),
            new Class<?>[] { iface },
            new InvocationHandler() {
                public Object invoke(Object proxy, Method method, Object[] args) {
                    String mn = method.getName();
                    if ("toString".equals(mn)) return "Moi3PttModeFPAResponse";
                    if ("hashCode".equals(mn)) return Integer.valueOf(System.identityHashCode(proxy));
                    if ("equals".equals(mn)) return Boolean.valueOf(args != null && args.length == 1 && proxy == args[0]);
                    StringBuilder sb = new StringBuilder();
                    sb.append("resp ").append(mn).append('(');
                    if (args != null) {
                        for (int i = 0; i < args.length; i++) {
                            if (i > 0) sb.append(", ");
                            sb.append(String.valueOf(args[i]));
                        }
                    }
                    sb.append(')');
                    log(sb.toString());
                    return defaultReturnValue(method.getReturnType());
                }
            }
        );
    }

    private boolean isListenerMethod(int typeIdx, int methodId, int fallbackMid, String expectedName) {
        if (utilsGetListenerMethodName != null && typeIdx >= 0) {
            try {
                Object res = utilsGetListenerMethodName.invoke(null, Integer.valueOf(typeIdx), Integer.valueOf(methodId));
                if (expectedName.equals(res)) {
                    return true;
                }
                if (res instanceof String && ((String) res).length() > 0 && !"unknown".equals(res)) {
                    return false;
                }
            } catch (Throwable ignored) {
                // fallback to methodId
            }
        }
        return methodId == fallbackMid;
    }

    private Class<?> resolveInterceptorInterface(Object dsiProxy) {
        try {
            Method[] methods = dsiProxy.getClass().getMethods();
            for (int i = 0; i < methods.length; i++) {
                Method m = methods[i];
                if (!"addListenerInterceptor".equals(m.getName())) continue;
                Class<?>[] p = m.getParameterTypes();
                if (p.length >= 2) {
                    Class<?> last = p[p.length - 1];
                    if (last != null && last.isInterface()) {
                        return last;
                    }
                }
            }
        } catch (Throwable ignored) {
            // fallback
        }
        try {
            Class<?> cls = Class.forName(DSI_INTERCEPTOR, false, dsiProxy.getClass().getClassLoader());
            if (cls != null && cls.isInterface()) return cls;
        } catch (Throwable ignored) {
            // fallback
        }
        return findLoadedClass(DSI_INTERCEPTOR);
    }

    private Class<?> resolveDsiUtils(Object dsiProxy) {
        try {
            return Class.forName(DSI_UTILS, true, dsiProxy.getClass().getClassLoader());
        } catch (Throwable ignored) {
            return findLoadedClass(DSI_UTILS);
        }
    }

    private void initUtilsMethods(Class<?> utilsCls) {
        try {
            utilsGetTypeIndex = findMethodAccessible(utilsCls, "getTypeIndex", new Class<?>[] { Class.class });
        } catch (Throwable ignored) {
            utilsGetTypeIndex = null;
        }
        try {
            utilsGetListenerMethodName = findMethodAccessible(utilsCls, "getRuntimeListenerMethodName",
                new Class<?>[] { int.class, int.class });
        } catch (Throwable ignored) {
            utilsGetListenerMethodName = null;
        }
    }

    private int resolveTypeIndex(Class<?> targetCls) {
        if (utilsGetTypeIndex == null || targetCls == null) return -1;
        try {
            Object res = utilsGetTypeIndex.invoke(null, targetCls);
            if (res instanceof Number) return ((Number) res).intValue();
        } catch (Throwable ignored) {
            // fallback
        }
        return -1;
    }

    private List<Object> extractListLikeItems(Object obj, int maxItems) {
        if (obj == null) return null;
        if (obj instanceof List<?>) {
            List<?> list = (List<?>) obj;
            List<Object> out = new ArrayList<Object>();
            int limit = Math.min(list.size(), maxItems);
            for (int i = 0; i < limit; i++) out.add(list.get(i));
            return out;
        }
        try {
            Method mSize = findMethodAccessible(obj.getClass(), "size", new Class<?>[0]);
            Method mGet = findMethodAccessible(obj.getClass(), "get", new Class<?>[] { int.class });
            if (mSize != null && mGet != null && (mSize.getReturnType() == int.class || mSize.getReturnType() == Integer.class)) {
                Object szObj = mSize.invoke(obj);
                if (szObj instanceof Number) {
                    int sz = ((Number) szObj).intValue();
                    List<Object> out = new ArrayList<Object>();
                    int limit = Math.min(Math.max(sz, 0), maxItems);
                    for (int i = 0; i < limit; i++) out.add(mGet.invoke(obj, Integer.valueOf(i)));
                    return out;
                }
            }
        } catch (Throwable ignored) {
            // fallback
        }
        try {
            Method mToArr = findMethodAccessible(obj.getClass(), "toArray", new Class<?>[0]);
            if (mToArr != null && mToArr.getReturnType().isArray()) {
                Object arr = mToArr.invoke(obj);
                if (arr != null) {
                    int len = Array.getLength(arr);
                    List<Object> out = new ArrayList<Object>();
                    int limit = Math.min(len, maxItems);
                    for (int i = 0; i < limit; i++) out.add(Array.get(arr, i));
                    return out;
                }
            }
        } catch (Throwable ignored) {
            // fallback
        }
        try {
            Method mIt = findMethodAccessible(obj.getClass(), "iterator", new Class<?>[0]);
            if (mIt != null) {
                Object itObj = mIt.invoke(obj);
                if (itObj instanceof Iterator<?>) {
                    Iterator<?> it = (Iterator<?>) itObj;
                    List<Object> out = new ArrayList<Object>();
                    int count = 0;
                    while (it.hasNext() && count < maxItems) {
                        out.add(it.next());
                        count++;
                    }
                    return out;
                }
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }

    private Object findDsiProxy() {
        try {
            Class<?> factory = findLoadedClass("de.vw.mib.asl.framework.api.dsiproxy.DSIProxyFactory");
            if (factory != null) {
                Method mGetApi = findMethodAccessible(factory, "getDSIProxyAPI", new Class<?>[0]);
                if (mGetApi != null) {
                    Object api = mGetApi.invoke(null);
                    if (api != null) {
                        return invokeMethod(api, "getDSIProxy", new Class<?>[0]);
                    }
                }
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }

    private Class<?> loadNestedClass(Class<?> outer, String suffix) {
        String name = outer.getName() + suffix;
        Class<?> loaded = findLoadedClass(name);
        if (loaded != null) return loaded;
        try {
            return Class.forName(name, false, outer.getClassLoader());
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static int toInt(Object o, int fallback) {
        return (o instanceof Number) ? ((Number) o).intValue() : fallback;
    }

    private static Object defaultReturnValue(Class<?> ret) {
        if (ret == void.class || !ret.isPrimitive()) return null;
        if (ret == boolean.class) return Boolean.FALSE;
        if (ret == byte.class) return Byte.valueOf((byte) 0);
        if (ret == short.class) return Short.valueOf((short) 0);
        if (ret == char.class) return Character.valueOf('\0');
        if (ret == int.class) return Integer.valueOf(0);
        if (ret == long.class) return Long.valueOf(0L);
        if (ret == float.class) return Float.valueOf(0.0f);
        if (ret == double.class) return Double.valueOf(0.0);
        return null;
    }

    private Method findMethodAccessible(Class<?> cls, String name, Class<?>[] types) {
        if (cls == null) return null;
        try {
            Method m = cls.getMethod(name, types);
            m.setAccessible(true);
            return m;
        } catch (Throwable ignored) {
            // fallback
        }
        for (Class<?> cur = cls; cur != null; cur = cur.getSuperclass()) {
            try {
                Method m = cur.getDeclaredMethod(name, types);
                m.setAccessible(true);
                return m;
            } catch (Throwable ignored) {
                // continue
            }
            Class<?>[] ifaces = cur.getInterfaces();
            for (int i = 0; i < ifaces.length; i++) {
                Method m = findMethodAccessible(ifaces[i], name, types);
                if (m != null) return m;
            }
        }
        return null;
    }

    private Object invokeMethod(Object target, String name, Class<?>[] types, Object... args) throws Exception {
        if (target == null) {
            throw new IllegalArgumentException("target is null for " + name);
        }
        Method m = findMethodAccessible(target.getClass(), name, types);
        if (m == null) {
            throw new NoSuchMethodException(target.getClass().getName() + "." + name);
        }
        return m.invoke(target, args);
    }

    private Class<?> findLoadedClass(String name) {
        Class<?>[] classes = inst.getAllLoadedClasses();
        if (classes == null) return null;
        for (int i = 0; i < classes.length; i++) {
            Class<?> c = classes[i];
            if (c != null && name.equals(c.getName())) return c;
        }
        return null;
    }

    private Object findBundleContext() {
        try {
            Class<?> sm = findLoadedClass("de.vw.mib.asl.framework.internal.framework.ServiceManager");
            if (sm != null) {
                Field f = sm.getDeclaredField("bundleContext");
                f.setAccessible(true);
                Object ctx = f.get(null);
                if (ctx != null) return ctx;
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }

    private Object findAslRegistry(Object bundleContext) {
        try {
            Object ref = invokeMethod(bundleContext, "getServiceReference", new Class<?>[] { String.class }, "de.vw.mib.asl.clientapi.ASLClientAPIRegistry");
            if (ref == null) return null;
            Method[] methods = bundleContext.getClass().getMethods();
            for (int i = 0; i < methods.length; i++) {
                Method m = methods[i];
                if (!"getService".equals(m.getName())) continue;
                Class<?>[] params = m.getParameterTypes();
                if (params.length == 1 && params[0].isAssignableFrom(ref.getClass())) {
                    m.setAccessible(true);
                    return m.invoke(bundleContext, ref);
                }
            }
        } catch (Throwable ignored) {
            // ignore
        }
        return null;
    }
}

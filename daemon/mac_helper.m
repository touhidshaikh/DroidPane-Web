// DroidPane's native macOS helper. The Python daemon starts it with one of these jobs:
//
//   droidpane-mac-helper displays                 prints the list of displays, again after every change
//   droidpane-mac-helper virtual W H              adds a virtual display; it exists while this runs
//   droidpane-mac-helper stream ID W H FPS BPS FD H.264 (Annex B) of one display on stdout;
//                                                 "bitrate N" on stdin changes the bitrate on the fly.
//                                                 With FD > 0 the Mac's sound goes there, 48 kHz 16-bit stereo
//   droidpane-mac-helper encodertest W H FPS BPS  one second of a made-up picture, without any capture
//   droidpane-mac-helper clipboard                text clipboard, both ways, one JSON object per line
//
// Every job ends when stdin closes, so nothing (above all no unseen display) stays behind when the
// daemon stops or crashes. Build: build-mac-helper.sh   Needs macOS 13 or later.
//
// Only one process may capture at a time. macOS (replayd) tells capturing programs apart by their file, so
// when a second process of this helper starts or ends its capture, the first one loses its stream, often
// without any error. That is why picture and sound share one stream, and why the daemon waits for the old
// helper to be gone before it starts the next.
//
// CGVirtualDisplay is a private Apple API: a macOS update can change it. Everything about it is in
// job_virtual(); when it fails, the daemon mirrors the main display instead.
#import <AppKit/AppKit.h>
#import <CoreMedia/CoreMedia.h>
#import <Foundation/Foundation.h>
#import <ScreenCaptureKit/ScreenCaptureKit.h>
#import <VideoToolbox/VideoToolbox.h>
#include <signal.h>
#include <stdatomic.h>
#include <string.h>
#include <unistd.h>

static void die(NSString *msg) {
    fprintf(stderr, "helper: %s\n", msg.UTF8String);
    fflush(stderr);
    exit(1);
}

static void note(NSString *msg) {
    fprintf(stderr, "helper: %s\n", msg.UTF8String);
    fflush(stderr);
}

static void write_all(const void *p, size_t n) {
    const char *c = p;
    while (n > 0) {
        ssize_t k = write(STDOUT_FILENO, c, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) exit(0);  // the daemon went away
        c += k;
        n -= (size_t)k;
    }
}

// How far the capture has come, for the message when no picture arrives.
static _Atomic(const char *) g_stage = "asking macOS for the displays";
static atomic_bool g_sent;  // the first encoded picture is out

static void print_json(id obj) {
    NSData *d = [NSJSONSerialization dataWithJSONObject:obj options:0 error:nil];
    NSMutableData *line = [NSMutableData dataWithData:d];
    [line appendBytes:"\n" length:1];
    write_all(line.bytes, line.length);
}

// Calls `handle` for each line on stdin; exits when stdin closes.
static void read_commands(void (^handle)(NSString *line)) {
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        char *buf = NULL;
        size_t cap = 0;
        ssize_t n;
        while ((n = getline(&buf, &cap, stdin)) > 0) {
            @autoreleasepool {
                NSString *s = [[NSString alloc] initWithBytes:buf length:(NSUInteger)n encoding:NSUTF8StringEncoding];
                s = [s stringByTrimmingCharactersInSet:NSCharacterSet.newlineCharacterSet];
                if (s && handle) handle(s);
            }
        }
        exit(0);
    });
}

// ---------------------------------------------------------------------------- displays
// Positions and sizes are in points, the unit that mouse events use too.
static NSArray *display_list(void) {
    CGDirectDisplayID ids[32];
    uint32_t n = 0;
    NSMutableArray *out = [NSMutableArray array];
    if (CGGetOnlineDisplayList(32, ids, &n) != kCGErrorSuccess) return out;
    for (uint32_t i = 0; i < n; i++) {
        CGRect r = CGDisplayBounds(ids[i]);
        [out addObject:@{
            @"id" : @(ids[i]),
            @"x" : @((int)r.origin.x),
            @"y" : @((int)r.origin.y),
            @"w" : @((int)r.size.width),
            @"h" : @((int)r.size.height),
            @"main" : @((BOOL)(CGDisplayIsMain(ids[i]) != 0)),
            @"active" : @((BOOL)(CGDisplayIsActive(ids[i]) != 0)),
            @"mirrors" : @(CGDisplayMirrorsDisplay(ids[i])),
        }];
    }
    return out;
}

static void job_displays(void) {
    __block NSArray *last = nil;
    void (^tick)(void) = ^{
        NSArray *now = display_list();
        if (![now isEqual:last]) {
            last = now;
            print_json(now);
        }
    };
    tick();
    // Display changes reach a process through its main run loop, which CFRunLoopRun() serves.
    [NSTimer scheduledTimerWithTimeInterval:0.4 repeats:YES block:^(NSTimer *t) { tick(); }];
    read_commands(nil);
    CFRunLoopRun();
}

// ---------------------------------------------------------------------------- virtual display
@interface DPVirtualDescriptor : NSObject  // CGVirtualDisplayDescriptor
@property(nonatomic) unsigned int vendorID, productID, serialNum;
@property(strong, nonatomic) NSString *name;
@property(nonatomic) CGSize sizeInMillimeters;
@property(nonatomic) unsigned int maxPixelsWide, maxPixelsHigh;
@property(nonatomic) CGPoint redPrimary, greenPrimary, bluePrimary, whitePoint;
@property(strong, nonatomic) dispatch_queue_t queue;
@property(copy, nonatomic) void (^terminationHandler)(id, id);
@end
@interface DPVirtualMode : NSObject  // CGVirtualDisplayMode; width and height are 32-bit, not double
- (instancetype)initWithWidth:(unsigned int)w height:(unsigned int)h refreshRate:(double)hz;
@end
@interface DPVirtualSettings : NSObject  // CGVirtualDisplaySettings
@property(strong, nonatomic) NSArray *modes;
@property(nonatomic) unsigned int hiDPI;
@end
@interface DPVirtualDisplay : NSObject  // CGVirtualDisplay
@property(readonly, nonatomic) unsigned int displayID;
- (instancetype)initWithDescriptor:(id)descriptor;
- (BOOL)applySettings:(id)settings;
@end

static id private_new(NSString *name) {
    Class c = NSClassFromString(name);
    if (!c) die([NSString stringWithFormat:@"this macOS version has no %@", name]);
    return [c alloc];
}

static BOOL set_display_mode(CGDirectDisplayID display, size_t w, size_t h) {
    BOOL ok = NO;
    CFArrayRef modes = CGDisplayCopyAllDisplayModes(display, NULL);
    for (CFIndex i = 0; modes && !ok && i < CFArrayGetCount(modes); i++) {
        CGDisplayModeRef m = (CGDisplayModeRef)CFArrayGetValueAtIndex(modes, i);
        if (CGDisplayModeGetWidth(m) == w && CGDisplayModeGetHeight(m) == h)
            ok = CGDisplaySetDisplayMode(display, m, NULL) == kCGErrorSuccess;
    }
    if (modes) CFRelease(modes);
    return ok;
}

static DPVirtualDisplay *g_virtual;  // the display lives as long as this object

static void job_virtual(unsigned int w, unsigned int h) {
    DPVirtualDescriptor *d = [private_new(@"CGVirtualDisplayDescriptor") init];
    d.queue = dispatch_get_main_queue();
    d.name = @"DroidPane";
    d.maxPixelsWide = w;
    d.maxPixelsHigh = h;
    d.sizeInMillimeters = CGSizeMake(w * 25.4 / 160, h * 25.4 / 160);  // about an 11" tablet
    d.vendorID = 0x4450;   // the same numbers every time, so macOS remembers where the user put it
    d.productID = 0x5031;
    d.serialNum = (w << 16) | h;
    d.redPrimary = CGPointMake(0.640, 0.330);  // sRGB; without these macOS 27 returns no display
    d.greenPrimary = CGPointMake(0.300, 0.600);
    d.bluePrimary = CGPointMake(0.150, 0.060);
    d.whitePoint = CGPointMake(0.3127, 0.3290);
    if ([d respondsToSelector:@selector(setTerminationHandler:)])
        d.terminationHandler = ^(id a, id b) { die(@"macOS removed the virtual display"); };

    DPVirtualDisplay *v = [private_new(@"CGVirtualDisplay") initWithDescriptor:d];
    if (!v) die(@"macOS refused to create the virtual display");
    DPVirtualSettings *s = [private_new(@"CGVirtualDisplaySettings") init];
    s.hiDPI = 0;
    s.modes = @[ [private_new(@"CGVirtualDisplayMode") initWithWidth:w height:h refreshRate:60.0] ];
    if (![v applySettings:s]) die(@"macOS refused the size of the virtual display");
    g_virtual = v;

    read_commands(nil);
    CGDirectDisplayID me = v.displayID;
    __block int tries = 0;
    [NSTimer scheduledTimerWithTimeInterval:0.25 repeats:YES block:^(NSTimer *t) {
        CGRect r = CGDisplayBounds(me);
        BOOL online = CGDisplayIsOnline(me) != 0, mirrored = CGDisplayMirrorsDisplay(me) != kCGNullDirectDisplay;
        BOOL size_ok = (unsigned)r.size.width == w && (unsigned)r.size.height == h;
        tries++;
        if (online && !mirrored && (size_ok || (tries > 24 && r.size.width > 1))) {
            print_json(@{ @"id" : @(me) });
            [t invalidate];
        } else if (online && mirrored && tries % 4 == 2) {  // macOS chose "mirror": make it an extra screen
            CGDisplayConfigRef c;
            if (CGBeginDisplayConfiguration(&c) == kCGErrorSuccess) {
                CGConfigureDisplayMirrorOfDisplay(c, me, kCGNullDirectDisplay);
                CGCompleteDisplayConfiguration(c, kCGConfigureForSession);
            }
        } else if (online && !size_ok && tries % 4 == 0) {
            set_display_mode(me, w, h);
        } else if (tries > 60) {
            die(@"the virtual display did not come up");
        }
    }];
    CFRunLoopRun();
}

// ---------------------------------------------------------------------------- capture and encode
static void find_display(CGDirectDisplayID want, int tries, void (^found)(SCDisplay *)) {
    [SCShareableContent getShareableContentExcludingDesktopWindows:NO onScreenWindowsOnly:NO
        completionHandler:^(SCShareableContent *content, NSError *err) {
            for (SCDisplay *d in content.displays)
                if (d.displayID == want || want == kCGNullDirectDisplay) {
                    found(d);
                    return;
                }
            if (err && err.code == SCStreamErrorUserDeclined)
                die(@"PERMISSION screen: allow DroidPane in System Settings > Privacy & Security > Screen Recording");
            if (tries <= 0)
                die(err ? err.localizedDescription : @"the display is not available for capture");
            // a display that has just appeared takes a moment to show up here
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC / 2),
                           dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0),
                           ^{ find_display(want, tries - 1, found); });
        }];
}

static void send_sound(CMSampleBufferRef sb, int fd) {
    CMItemCount frames = CMSampleBufferGetNumSamples(sb);
    const AudioStreamBasicDescription *fmt =
        CMAudioFormatDescriptionGetStreamBasicDescription(CMSampleBufferGetFormatDescription(sb));
    if (frames <= 0 || !fmt || !(fmt->mFormatFlags & kAudioFormatFlagIsFloat) || fmt->mBitsPerChannel != 32) return;
    size_t need = 0;
    CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(sb, &need, NULL, 0, NULL, NULL, 0, NULL);
    AudioBufferList *list = malloc(need);
    CMBlockBufferRef block = NULL;
    if (list && CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
                    sb, NULL, list, need, NULL, NULL, kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment,
                    &block) == noErr && list->mNumberBuffers > 0) {
        BOOL split = (fmt->mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0;
        const float *l = list->mBuffers[0].mData, *r = l;
        size_t step = split ? 1 : fmt->mChannelsPerFrame;
        if (split && list->mNumberBuffers > 1) r = list->mBuffers[1].mData;
        if (!split && fmt->mChannelsPerFrame > 1) r = l + 1;
        NSMutableData *out = [NSMutableData dataWithLength:(NSUInteger)frames * 4];
        int16_t *o = out.mutableBytes;
        for (CMItemCount i = 0; l && r && i < frames; i++) {
            float a = l[(size_t)i * step], b = r[(size_t)i * step];
            *o++ = (int16_t)(fmaxf(-1, fminf(1, a)) * 32767);
            *o++ = (int16_t)(fmaxf(-1, fminf(1, b)) * 32767);
        }
        const char *p = out.bytes;
        for (size_t left = out.length; left > 0;) {
            ssize_t k = write(fd, p, left);
            if (k < 0 && errno == EINTR) continue;
            if (k <= 0) break;  // nobody listens any more; the picture goes on
            p += k;
            left -= (size_t)k;
        }
    }
    if (block) CFRelease(block);
    free(list);
}

@interface DPStream : NSObject <SCStreamOutput, SCStreamDelegate>
@property(strong) SCStream *stream;
@property(strong) dispatch_queue_t queue;  // everything below happens on this queue
@property(strong) dispatch_source_t idle;
@property int soundFd;  // 0: no sound
- (void)startDisplay:(SCDisplay *)d width:(int)w height:(int)h fps:(int)fps bitrate:(int)bps;
- (void)testEncoder:(int)w height:(int)h fps:(int)fps bitrate:(int)bps;
- (void)setBitrate:(int)bps;
@end

@implementation DPStream {
    VTCompressionSessionRef _enc;
    CVPixelBufferRef _last;       // newest picture, sent again while the screen does not change
    CFAbsoluteTime _lastTime;
    atomic_int _busy;             // pictures inside the encoder
    int _w, _h, _fps, _bps;
    BOOL _encodeFailed;
    BOOL _software;               // Apple's software encoder: it holds pictures back, see encode:
}

static void put_nal(NSMutableData *out, const uint8_t *p, size_t n) {
    [out appendBytes:"\0\0\0\1" length:4];
    [out appendBytes:p length:n];
}

// The encoder gives length-prefixed units; Android wants Annex B with the headers in every key frame.
static void encoded(void *ref, void *frame, OSStatus status, VTEncodeInfoFlags flags, CMSampleBufferRef sb) {
    DPStream *me = (__bridge DPStream *)ref;
    atomic_fetch_sub(&me->_busy, 1);
    if (status != noErr || !sb || !CMSampleBufferDataIsReady(sb)) {
        static atomic_bool told;
        if (!atomic_exchange(&told, true))
            note([NSString stringWithFormat:@"the encoder gave no picture (%d, flags %u)", (int)status, (unsigned)flags]);
        return;
    }
    @autoreleasepool {
        NSMutableData *out = [NSMutableData dataWithCapacity:CMSampleBufferGetTotalSampleSize(sb) + 128];
        put_nal(out, (const uint8_t *)"\x09\x10", 2);  // access unit delimiter: the daemon counts frames by it
        CFArrayRef att = CMSampleBufferGetSampleAttachmentsArray(sb, false);
        BOOL key = YES;
        if (att && CFArrayGetCount(att) > 0)
            key = !CFDictionaryContainsKey((CFDictionaryRef)CFArrayGetValueAtIndex(att, 0),
                                           kCMSampleAttachmentKey_NotSync);
        int lenSize = 4;
        CMFormatDescriptionRef fmt = CMSampleBufferGetFormatDescription(sb);
        size_t count = 0;
        CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt, 0, NULL, NULL, &count, &lenSize);
        for (size_t i = 0; key && i < count; i++) {
            const uint8_t *p = NULL;
            size_t n = 0;
            if (CMVideoFormatDescriptionGetH264ParameterSetAtIndex(fmt, i, &p, &n, NULL, NULL) == noErr)
                put_nal(out, p, n);
        }
        CMBlockBufferRef bb = CMSampleBufferGetDataBuffer(sb);
        size_t total = bb ? CMBlockBufferGetDataLength(bb) : 0;
        NSMutableData *raw = [NSMutableData dataWithLength:total];
        if (!total || CMBlockBufferCopyDataBytes(bb, 0, total, raw.mutableBytes) != noErr) return;
        const uint8_t *p = raw.bytes;
        for (size_t at = 0; at + (size_t)lenSize <= total;) {
            size_t n = 0;
            for (int i = 0; i < lenSize; i++) n = n << 8 | p[at + (size_t)i];
            at += (size_t)lenSize;
            if (n == 0 || n > total - at) break;
            if ((p[at] & 0x1f) != 9) put_nal(out, p + at, n);
            at += n;
        }
        write_all(out.bytes, out.length);
        if (!atomic_exchange(&g_sent, true)) note(@"first picture sent");
    }
}

- (BOOL)set:(CFStringRef)key to:(id)value {
    OSStatus r = VTSessionSetProperty(_enc, key, (__bridge CFTypeRef)value);
    if (r != noErr) note([NSString stringWithFormat:@"encoder option %@ not accepted (%d)", (__bridge NSString *)key, (int)r]);
    return r == noErr;
}

- (void)applyBitrate {
    [self set:kVTCompressionPropertyKey_AverageBitRate to:@(_bps)];
    // at most 1.5 times the average within any half second, so that one busy moment cannot fill the network
    // (some encoders, such as the one in Intel virtual machines, only take whole seconds)
    if (![self set:kVTCompressionPropertyKey_DataRateLimits to:@[ @(_bps * 3 / 32), @0.5 ]])
        [self set:kVTCompressionPropertyKey_DataRateLimits to:@[ @(_bps * 3 / 16), @1 ]];
}

- (void)makeEncoder {
    NSDictionary *spec = @{(__bridge NSString *)kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder : @YES};
    OSStatus r = VTCompressionSessionCreate(NULL, _w, _h, kCMVideoCodecType_H264, (__bridge CFDictionaryRef)spec, NULL,
                                            NULL, encoded, (__bridge void *)self, &_enc);
    if (r != noErr) die([NSString stringWithFormat:@"no H.264 encoder (%d)", (int)r]);
    [self set:kVTCompressionPropertyKey_RealTime to:@YES];
    [self set:kVTCompressionPropertyKey_AllowFrameReordering to:@NO];
    [self set:kVTCompressionPropertyKey_ProfileLevel to:(__bridge id)kVTProfileLevel_H264_High_AutoLevel];
    [self set:kVTCompressionPropertyKey_ExpectedFrameRate to:@(_fps)];
    [self set:kVTCompressionPropertyKey_MaxKeyFrameInterval to:@(_fps)];
    [self set:kVTCompressionPropertyKey_MaxKeyFrameIntervalDuration to:@1.0];
    [self set:kVTCompressionPropertyKey_PrioritizeEncodingSpeedOverQuality to:@YES];
    [self applyBitrate];
    VTCompressionSessionPrepareToEncodeFrames(_enc);
    CFBooleanRef hardware = NULL;
    OSStatus known = VTSessionCopyProperty(_enc, kVTCompressionPropertyKey_UsingHardwareAcceleratedVideoEncoder, NULL, &hardware);
    _software = known != noErr || !hardware || !CFBooleanGetValue(hardware);
    if (hardware) CFRelease(hardware);
    note(_software ? @"video encoder: software (this Mac offers no hardware encoder)" : @"video encoder: hardware");
}

- (void)encode:(CVPixelBufferRef)px {
    if (atomic_load(&_busy) > 2) {
        // The encoder is behind: skip a picture instead of adding delay. But if nothing moves any more, it is
        // waiting for further pictures while we wait for its output: make it finish the ones it has.
        if (CFAbsoluteTimeGetCurrent() - _lastTime < 0.3) return;
        VTCompressionSessionCompleteFrames(_enc, kCMTimeInvalid);
        if (atomic_load(&_busy) > 2) return;
    }
    atomic_fetch_add(&_busy, 1);
    _lastTime = CFAbsoluteTimeGetCurrent();
    OSStatus r = VTCompressionSessionEncodeFrame(_enc, px, CMClockGetTime(CMClockGetHostTimeClock()), kCMTimeInvalid,
                                                 NULL, NULL, NULL);
    if (r != noErr) {
        atomic_fetch_sub(&_busy, 1);
        if (!_encodeFailed) note([NSString stringWithFormat:@"the encoder refused a picture (%d)", (int)r]);
        _encodeFailed = YES;
        if (r == kVTInvalidSessionErr) die(@"the encoder stopped");  // the daemon starts a new helper
    } else if (_software) {
        // Without this the software encoder collects several pictures before it gives the first one back.
        VTCompressionSessionCompleteFrames(_enc, kCMTimeInvalid);
    }
}

- (void)startDisplay:(SCDisplay *)d width:(int)w height:(int)h fps:(int)fps bitrate:(int)bps {
    _w = w, _h = h, _fps = fps, _bps = bps;
    self.queue = dispatch_queue_create("droidpane.stream",
                                       dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL,
                                                                               QOS_CLASS_USER_INTERACTIVE, 0));
    [self makeEncoder];
    SCStreamConfiguration *c = [[SCStreamConfiguration alloc] init];
    c.width = (size_t)w;
    c.height = (size_t)h;
    c.scalesToFit = YES;
    c.pixelFormat = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    c.minimumFrameInterval = CMTimeMake(1, fps);
    c.queueDepth = 5;
    c.showsCursor = YES;
    if (self.soundFd > 0) {
        c.capturesAudio = YES;
        c.sampleRate = 48000;
        c.channelCount = 2;
        c.excludesCurrentProcessAudio = YES;
    }
    SCContentFilter *f = [[SCContentFilter alloc] initWithDisplay:d excludingWindows:@[]];
    self.stream = [[SCStream alloc] initWithFilter:f configuration:c delegate:self];
    NSError *err = nil;
    if (![self.stream addStreamOutput:self type:SCStreamOutputTypeScreen sampleHandlerQueue:self.queue error:&err])
        die(err.localizedDescription);
    if (self.soundFd > 0 && ![self.stream addStreamOutput:self type:SCStreamOutputTypeAudio
                                       sampleHandlerQueue:dispatch_queue_create("droidpane.sound", DISPATCH_QUEUE_SERIAL)
                                                    error:&err])
        note([@"no sound: " stringByAppendingString:err.localizedDescription]);
    g_stage = "starting the capture";
    [self.stream startCaptureWithCompletionHandler:^(NSError *e) {
        if (e && e.code == SCStreamErrorUserDeclined)
            die(@"PERMISSION screen: allow DroidPane in System Settings > Privacy & Security > Screen Recording");
        if (e) die([@"capture did not start: " stringByAppendingString:e.localizedDescription]);
        note([NSString stringWithFormat:@"capturing at %dx%d, up to %d fps", w, h, fps]);
        const char *was = "starting the capture";  // the first picture can be faster than this message
        atomic_compare_exchange_strong(&g_stage, &was, "the capture runs but gives no picture");
    }];
    // macOS sends pictures only when something changes. Twice a second, send the last one again: the
    // picture sharpens, and a tablet that lost data gets its key frame.
    self.idle = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, self.queue);
    dispatch_source_set_timer(self.idle, DISPATCH_TIME_NOW, NSEC_PER_SEC / 4, NSEC_PER_SEC / 50);
    dispatch_source_set_event_handler(self.idle, ^{
        if (self->_last && CFAbsoluteTimeGetCurrent() - self->_lastTime > 0.45) [self encode:self->_last];
    });
    dispatch_resume(self.idle);
}

- (void)testEncoder:(int)w height:(int)h fps:(int)fps bitrate:(int)bps {
    _w = w, _h = h, _fps = fps, _bps = bps;
    [self makeEncoder];
    for (int i = 0; i < fps; i++) {
        CVPixelBufferRef px = NULL;
        if (CVPixelBufferCreate(NULL, (size_t)w, (size_t)h, kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                                (__bridge CFDictionaryRef)@{(__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey : @{}},
                                &px) != kCVReturnSuccess)
            die(@"no memory for a test picture");
        CVPixelBufferLockBaseAddress(px, 0);
        for (size_t plane = 0; plane < 2; plane++) {
            uint8_t *p = CVPixelBufferGetBaseAddressOfPlane(px, plane);
            size_t row = CVPixelBufferGetBytesPerRowOfPlane(px, plane), rows = CVPixelBufferGetHeightOfPlane(px, plane);
            for (size_t y = 0; y < rows; y++) memset(p + y * row, plane ? 128 : (int)(40 + (y + (size_t)i * 4) % 160), row);
        }
        CVPixelBufferUnlockBaseAddress(px, 0);
        for (int ms = 0; ms < 400 && atomic_load(&_busy) > 2; ms++) usleep(1000);
        [self encode:px];
        CVPixelBufferRelease(px);
        usleep(1000000 / (unsigned)fps);
    }
    VTCompressionSessionCompleteFrames(_enc, kCMTimeInvalid);
}

- (void)setBitrate:(int)bps {
    dispatch_async(self.queue, ^{
        self->_bps = bps;
        [self applyBitrate];
    });
}

- (void)stream:(SCStream *)s didOutputSampleBuffer:(CMSampleBufferRef)sb ofType:(SCStreamOutputType)type {
    if (!CMSampleBufferIsValid(sb)) return;
    if (type == SCStreamOutputTypeAudio) send_sound(sb, self.soundFd);
    if (type != SCStreamOutputTypeScreen) return;
    CFArrayRef att = CMSampleBufferGetSampleAttachmentsArray(sb, false);
    if (!att || CFArrayGetCount(att) == 0) return;
    NSDictionary *info = (__bridge NSDictionary *)CFArrayGetValueAtIndex(att, 0);
    CVPixelBufferRef px = CMSampleBufferGetImageBuffer(sb);
    // "idle" pictures repeat the last one; take one only when there is nothing yet
    if (!px || ([info[SCStreamFrameInfoStatus] integerValue] != SCFrameStatusComplete && _last)) return;
    g_stage = "pictures arrive but the encoder gives nothing";
    CVPixelBufferRetain(px);
    if (_last) CVPixelBufferRelease(_last);
    _last = px;
    [self encode:px];
}

- (void)stream:(SCStream *)s didStopWithError:(NSError *)err {
    die([@"capture stopped: " stringByAppendingString:err.localizedDescription]);
}
@end

static DPStream *g_stream;

static void job_stream(CGDirectDisplayID display, int w, int h, int fps, int bps, int sound_fd) {
    find_display(display, 10, ^(SCDisplay *d) {
        dispatch_async(dispatch_get_main_queue(), ^{
            g_stream = [[DPStream alloc] init];
            g_stream.soundFd = sound_fd;
            [g_stream startDisplay:d width:w height:h fps:fps bitrate:bps];
        });
    });
    read_commands(^(NSString *line) {
        NSArray<NSString *> *p = [line componentsSeparatedByString:@" "];
        if (p.count == 2 && [p[0] isEqualToString:@"bitrate"] && p[1].intValue > 0) {
            int v = p[1].intValue;
            dispatch_async(dispatch_get_main_queue(), ^{ [g_stream setBitrate:v]; });
        }
    });
    // macOS can leave a capture waiting forever without an error. Then end; the daemon tries again.
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 7 * (int64_t)NSEC_PER_SEC),
                   dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        if (!atomic_load(&g_sent)) die([NSString stringWithFormat:@"no picture after 7 s (%s)", atomic_load(&g_stage)]);
    });
    CFRunLoopRun();
}

// ---------------------------------------------------------------------------- clipboard
static void job_clipboard(void) {
    NSPasteboard *pb = NSPasteboard.generalPasteboard;
    __block NSInteger seen = pb.changeCount;
    [NSTimer scheduledTimerWithTimeInterval:0.5 repeats:YES block:^(NSTimer *t) {
        if (pb.changeCount == seen) return;  // looks at the text only after something was copied
        seen = pb.changeCount;
        if ([pb.types containsObject:@"org.nspasteboard.ConcealedType"]) return;  // password managers
        NSString *s = [pb stringForType:NSPasteboardTypeString];
        if (s.length > 0 && s.length <= 65536) print_json(@{ @"s" : s });
    }];
    read_commands(^(NSString *line) {
        NSDictionary *m = [NSJSONSerialization JSONObjectWithData:[line dataUsingEncoding:NSUTF8StringEncoding]
                                                          options:0 error:nil];
        NSString *s = [m isKindOfClass:NSDictionary.class] ? m[@"s"] : nil;
        if (![s isKindOfClass:NSString.class]) return;
        dispatch_async(dispatch_get_main_queue(), ^{
            [pb clearContents];
            [pb setString:s forType:NSPasteboardTypeString];
            seen = pb.changeCount;  // do not send it back to the tablet
        });
    });
    CFRunLoopRun();
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        signal(SIGPIPE, SIG_IGN);
        NSString *job = argc > 1 ? @(argv[1]) : @"";
        int n[6] = {0};
        for (int i = 2; i < argc && i < 8; i++) n[i - 2] = atoi(argv[i]);
        CGMainDisplayID();  // connects this process to the window server
        if ([job isEqualToString:@"displays"]) job_displays();
        else if ([job isEqualToString:@"virtual"] && n[0] > 0 && n[1] > 0) job_virtual((unsigned)n[0], (unsigned)n[1]);
        else if ([job isEqualToString:@"stream"] && argc == 8)
            job_stream((CGDirectDisplayID)strtoul(argv[2], NULL, 10), n[1], n[2], n[3], n[4], n[5]);
        else if ([job isEqualToString:@"encodertest"] && argc == 6 && n[2] > 0)
            [[[DPStream alloc] init] testEncoder:n[0] height:n[1] fps:n[2] bitrate:n[3]];
        else if ([job isEqualToString:@"clipboard"]) job_clipboard();
        else die(@"usage: displays | virtual W H | stream ID W H FPS BPS FD | encodertest W H FPS BPS | clipboard");
    }
    return 0;
}

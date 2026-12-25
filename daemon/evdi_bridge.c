/*
 * evdi-bridge: create a virtual monitor with the kernel's EVDI driver (the same mechanism
 * DisplayLink docks use) and stream whatever the desktop draws on it to stdout as raw BGRA.
 *
 * The monitor is a real DRM output, so it shows up in the desktop's display settings
 * (X11 or Wayland, any GPU, any desktop environment).
 *
 *   evdi-bridge EDID_FILE WIDTH HEIGHT FPS
 *
 * stdout : a stream of 32-bit BMP images (54-byte header + top-down BGRA rows), one per frame,
 *          rate-limited to FPS and re-sent at ~10 Hz while the screen is idle. Every image states
 *          its own size, so the monitor can change resolution mid-stream (ffmpeg reads this with
 *          -f image2pipe -c:v bmp).
 * stderr : line protocol for the parent:  READY | MODE <w> <h> <hz> | ERROR <text>
 *
 * Needs the `evdi` kernel module (package evdi-dkms) and root (or an existing evdi device that
 * you can open) to create the device.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <evdi_lib.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define MAX_RECTS 16
#define IDLE_RESEND_MS 100

static volatile sig_atomic_t g_stop;

/*
 * Output is written by a separate thread. The main thread must NEVER block on stdout: if it
 * did (e.g. the parent has not started ffmpeg yet), it would stop answering the EVDI driver,
 * and the display server waits on the driver, which freezes the desktop for seconds. A slow
 * consumer therefore just makes us drop frames.
 */
#define BMP_HDR 54u
#define OUT_MAX (4096u * 4096u * 4u + BMP_HDR) /* virtual size only; pages are touched on use */
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_cv = PTHREAD_COND_INITIALIZER;
static unsigned char *g_out;
static size_t g_out_len;
static int g_out_busy;

static struct {
	evdi_handle h;
	unsigned char *buf;
	int w, hgt, stride;
	struct evdi_rect rects[MAX_RECTS];
	int dirty;        /* a new frame was grabbed and not yet written */
	int have_frame;   /* at least one frame grabbed in the current mode */
	int need_request; /* ask the driver for the next update */
} S;

static void on_signal(int sig) { (void)sig; g_stop = 1; }

static long long now_ms(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void fail(const char *msg)
{
	fprintf(stderr, "ERROR %s\n", msg);
	fflush(stderr);
	exit(1);
}

static int write_all(int fd, const unsigned char *p, size_t n)
{
	while (n) {
		ssize_t k = write(fd, p, n);
		if (k < 0) {
			if (errno == EINTR) continue;
			return -1;
		}
		p += k;
		n -= (size_t)k;
	}
	return 0;
}

static void put32(unsigned char *p, uint32_t v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }

/* BITMAPFILEHEADER + BITMAPINFOHEADER, 32 bpp, uncompressed, negative height = top-down rows */
static void bmp_header(unsigned char *h, int w, int hgt)
{
	uint32_t img = (uint32_t)w * (uint32_t)hgt * 4u;
	memset(h, 0, BMP_HDR);
	h[0] = 'B'; h[1] = 'M';
	put32(h + 2, BMP_HDR + img);
	put32(h + 10, BMP_HDR);
	put32(h + 14, 40);
	put32(h + 18, (uint32_t)w);
	put32(h + 22, (uint32_t)(-hgt));
	h[26] = 1;
	h[28] = 32;
	put32(h + 34, img);
}

static void *writer_thread(void *arg)
{
	(void)arg;
	for (;;) {
		pthread_mutex_lock(&g_mu);
		while (!g_out_busy) pthread_cond_wait(&g_cv, &g_mu);
		size_t len = g_out_len;
		pthread_mutex_unlock(&g_mu);
		if (write_all(1, g_out, len) < 0) { /* parent closed the pipe */
			g_stop = 1;
			return NULL;
		}
		pthread_mutex_lock(&g_mu);
		g_out_busy = 0;
		pthread_mutex_unlock(&g_mu);
	}
}

/* hand the current frame to the writer; returns 0 if the writer is still busy (frame dropped) */
static int submit_frame(void)
{
	size_t len = (size_t)S.stride * (size_t)S.hgt;
	if (len + BMP_HDR > OUT_MAX) return 0;
	pthread_mutex_lock(&g_mu);
	int ok = !g_out_busy;
	if (ok) {
		bmp_header(g_out, S.w, S.hgt);
		memcpy(g_out + BMP_HDR, S.buf, len);
		g_out_len = len + BMP_HDR;
		g_out_busy = 1;
		pthread_cond_signal(&g_cv);
	}
	pthread_mutex_unlock(&g_mu);
	return ok;
}

static void grab(void)
{
	int n = MAX_RECTS;
	evdi_grab_pixels(S.h, S.rects, &n);
	S.dirty = 1;
	S.have_frame = 1;
	S.need_request = 1;
}

static void on_update_ready(int buffer_id, void *user)
{
	(void)buffer_id; (void)user;
	grab();
}

static void on_mode_changed(struct evdi_mode m, void *user)
{
	(void)user;
	fprintf(stderr, "MODE %d %d %d\n", m.width, m.height, m.refresh_rate);
	fflush(stderr);
	if (S.buf) {
		evdi_unregister_buffer(S.h, 0);
		free(S.buf);
	}
	S.w = m.width;
	S.hgt = m.height;
	S.stride = m.width * 4;
	S.buf = calloc((size_t)S.stride, (size_t)m.height);
	if (!S.buf) fail("out of memory");
	struct evdi_buffer b = {
		.id = 0, .buffer = S.buf, .width = S.w, .height = S.hgt,
		.stride = S.stride, .rects = S.rects, .rect_count = MAX_RECTS,
	};
	evdi_register_buffer(S.h, b);
	S.dirty = 0;
	S.have_frame = 0;
	S.need_request = 1;
}

static void on_dpms(int mode, void *user) { (void)mode; (void)user; }
static void on_crtc_state(int state, void *user) { (void)state; (void)user; }

static evdi_handle open_device(void)
{
	for (int i = 0; i < 32; i++) {
		if (evdi_check_device(i) == AVAILABLE) {
			evdi_handle h = evdi_open(i);
			if (h != EVDI_INVALID_HANDLE) return h;
		}
	}
	if (evdi_add_device() > 0) {
		for (int i = 0; i < 32; i++) {
			if (evdi_check_device(i) == AVAILABLE) {
				evdi_handle h = evdi_open(i);
				if (h != EVDI_INVALID_HANDLE) return h;
			}
		}
	}
	return EVDI_INVALID_HANDLE;
}

int main(int argc, char **argv)
{
	if (argc != 5) {
		fprintf(stderr, "usage: %s EDID_FILE WIDTH HEIGHT FPS\n", argv[0]);
		return 2;
	}
	int fps = atoi(argv[4]);
	if (fps < 1 || fps > 240) fps = 60;
	int frame_ms = 1000 / fps;

	unsigned char edid[512];
	FILE *f = fopen(argv[1], "rb");
	if (!f) fail("cannot open EDID file");
	size_t edid_len = fread(edid, 1, sizeof edid, f);
	fclose(f);
	if (edid_len < 128 || edid_len % 128) fail("EDID file must be a multiple of 128 bytes");

	signal(SIGINT, on_signal);
	signal(SIGTERM, on_signal);
	signal(SIGPIPE, SIG_IGN);

	fcntl(1, F_SETPIPE_SZ, 1 << 20); /* 1 MB pipe: far fewer syscalls per 8 MB frame (best effort) */
	g_out = malloc(OUT_MAX);
	if (!g_out) fail("out of memory");
	pthread_t wt;
	if (pthread_create(&wt, NULL, writer_thread, NULL)) fail("cannot start writer thread");

	S.h = open_device();
	if (S.h == EVDI_INVALID_HANDLE)
		fail("no EVDI device. Is the 'evdi' kernel module installed and loaded, and are you root?");

	struct evdi_event_context ctx = {
		.dpms_handler = on_dpms,
		.mode_changed_handler = on_mode_changed,
		.update_ready_handler = on_update_ready,
		.crtc_state_handler = on_crtc_state,
		.user_data = NULL,
	};
	/* generous limits: let the desktop pick any mode the EDID offers */
	evdi_connect2(S.h, edid, (unsigned)edid_len, 4096u * 4096u, 4096u * 4096u * 60u);
	fprintf(stderr, "READY\n");
	fflush(stderr);

	evdi_selectable fd = evdi_get_event_ready(S.h);
	long long last_write = 0;

	while (!g_stop) {
		if (S.need_request && S.buf) {
			S.need_request = 0;
			if (evdi_request_update(S.h, 0)) grab(); /* update was already waiting */
		}

		long long now = now_ms();
		long long timeout = IDLE_RESEND_MS;
		if (S.have_frame) {
			long long due = S.dirty ? last_write + frame_ms : last_write + IDLE_RESEND_MS;
			timeout = due - now;
			if (timeout < 0) timeout = 0;
		}
		struct pollfd p = { .fd = fd, .events = POLLIN };
		int r = poll(&p, 1, (int)timeout);
		if (r < 0 && errno != EINTR) fail("poll failed");
		if (r > 0) evdi_handle_events(S.h, &ctx);

		now = now_ms();
		if (S.have_frame && S.buf) {
			int due = S.dirty ? (now - last_write >= frame_ms) : (now - last_write >= IDLE_RESEND_MS);
			if (due) {
				submit_frame(); /* drops the frame if the consumer is behind */
				last_write = now;
				S.dirty = 0;
			}
		}
	}

	evdi_disconnect(S.h);
	evdi_close(S.h);
	return 0;
}

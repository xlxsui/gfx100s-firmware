#ifndef SINGLE_H
#define SINGLE_H
/* Stateless, single image, non-overlapping buffers. Coordinates in 640 x 480.
 * eye[] contains two x,y pairs, (0,0) means absent. No anatomical assignment.
 * Pixels: mode 0 = Y8, 1 = Y0,Y1,unused,unused. len and stride in bytes.
 * Pass an aligned scratch area. Never alias it or the output with input. */
typedef struct {
    unsigned len,stride,mode,faces,ready;
    unsigned short cx,cy,h,eye[4],reserved;
} Observation;
typedef struct {
    unsigned short x,y,face,eye,contrast,calls;
} Suggestion;
enum { INVALID=-1, NO_FACE=0, COMPLETE=1, WEAK=2, NO_PEAK=3,
       EXISTING=4, UNRESOLVED=5, FIRST=6, EXTRA=7, TEXTURE=8 };
#define SINGLE_SCRATCH 2496
#ifdef _WIN32
#define API __declspec(dllexport)
#else
#define API
#endif
API int single(const Observation *f,const unsigned char *pixels,
               Suggestion *out,void *scratch,unsigned capacity);
#endif

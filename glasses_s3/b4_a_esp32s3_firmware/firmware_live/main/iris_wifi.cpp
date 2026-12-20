#include "iris_camera.h"
#include "iris_preprocess.h"
#include "model_contract.h"
#include "esp_camera.h"
#include "esp_camera_af.h"
#include "img_converters.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_random.h"
#include "esp_system.h"
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "mbedtls/base64.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#ifdef IRIS_V10
#include "iris_v10_virtual.h"
#endif
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <fcntl.h>
#include <unistd.h>
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "nvs_flash.h"
#ifndef IRIS_SECURITY_HARDENED
#include "esp_http_server.h"
#endif
#include "freertos/semphr.h"
#include "wifi_config.h"
#ifdef IRIS_VIRTUAL_BOARD
#include "esp_eth.h"
#endif

static constexpr int WIDTH=IRIS_SENSOR_WIDTH, HEIGHT=IRIS_SENSOR_HEIGHT;
static bool af_available=false;
static const char *TAG="IRIS_LIVE";
struct Roi { int x,y,w,h; };
// Search rectangle in display coordinates (sensor frame rotated 90 degrees counter-clockwise).
#ifndef IRIS_SECURITY_HARDENED
// PC demo only: the hardened build compiles out every route that returns pixels or features.
static bool valid_search(const Roi &r) {
    return r.w>=IRIS_MIN_SEARCH&&r.h>=IRIS_MIN_SEARCH&&r.w<=IRIS_VIEW_WIDTH&&r.h<=IRIS_VIEW_HEIGHT&&r.x>=0&&r.y>=0&&r.x<=IRIS_VIEW_WIDTH-r.w&&r.y<=IRIS_VIEW_HEIGHT-r.h;
}
static char *base64(const uint8_t *data,size_t size) {
    const size_t capacity=4*((size+2)/3)+1;
    auto *out=static_cast<unsigned char *>(heap_caps_malloc(capacity,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT));
    if(!out) return nullptr;
    size_t used=0;
    if(mbedtls_base64_encode(out,capacity,&used,data,size)!=0) {free(out);return nullptr;}
    out[used]=0;return reinterpret_cast<char *>(out);
}
#endif
static bool camera_active=false;
#ifdef IRIS_VIRTUAL_BOARD
// QEMU virtual board (build_hardened.sh virtual). There is no sensor: the PC uploads a 1024x768
// JPEG with POST /virtual/frame and every camera read returns it until the next upload. The frame
// lives in one PSRAM buffer of the camera frame buffer's size; it starts as the boot self-test eye.
extern const uint8_t virtual_boot_jpeg[] asm("_binary_eye_sensor_1024x768_jpg_start");
extern const uint8_t virtual_boot_jpeg_end[] asm("_binary_eye_sensor_1024x768_jpg_end");
static uint8_t *virtual_frame=nullptr;
static size_t virtual_bytes=0;
static camera_fb_t virtual_fb={};
static esp_err_t init_camera() {
    af_available=false;
    if(!virtual_frame) virtual_frame=(uint8_t *)heap_caps_malloc(IRIS_SHOT_JPEG_CAPACITY,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
    if(!virtual_frame) {ESP_LOGE(TAG,"CAMERA_MODE_INIT virtual frame buffer");return ESP_ERR_NO_MEM;}
    virtual_bytes=virtual_boot_jpeg_end-virtual_boot_jpeg;
    if(virtual_bytes>IRIS_SHOT_JPEG_CAPACITY) return ESP_ERR_INVALID_SIZE;
    memcpy(virtual_frame,virtual_boot_jpeg,virtual_bytes);
    camera_active=true;af_available=true;   // nothing to focus; the PC client requires autofocus=true
    ESP_LOGW(TAG,"CAMERA_MODE virtual (QEMU) frame_buffer=%u psram_free=%u largest=%u",(unsigned)IRIS_SHOT_JPEG_CAPACITY,
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),(unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM));
    return ESP_OK;
}
#else
static esp_err_t init_camera() {
    if(camera_active) {esp_camera_deinit();camera_active=false;}
    af_available=false;
    camera_config_t c={};
    c.pin_pwdn=-1;c.pin_reset=-1;c.pin_xclk=10;c.pin_sccb_sda=40;c.pin_sccb_scl=39;
    c.pin_d0=15;c.pin_d1=17;c.pin_d2=18;c.pin_d3=16;c.pin_d4=14;c.pin_d5=12;c.pin_d6=11;c.pin_d7=48;
    c.pin_vsync=38;c.pin_href=47;c.pin_pclk=13;
    // One continuous XGA mode for preview and SHOT; initialize only at startup.
    c.xclk_freq_hz=20000000;
    c.ledc_timer=LEDC_TIMER_0;c.ledc_channel=LEDC_CHANNEL_0;
    c.pixel_format=PIXFORMAT_JPEG;c.frame_size=FRAMESIZE_XGA;
    c.jpeg_quality=8;c.jpeg_buffer_size=512*1024;
    c.fb_count=1;c.fb_location=CAMERA_FB_IN_PSRAM;c.grab_mode=CAMERA_GRAB_WHEN_EMPTY;
    esp_err_t rc=esp_camera_init(&c);
    if(rc!=ESP_OK) {ESP_LOGE(TAG,"CAMERA_MODE_INIT err=%s",esp_err_to_name(rc));return rc;}
    camera_active=true;
    sensor_t *sensor=esp_camera_sensor_get();
    if(!sensor||sensor->id.PID!=OV5640_PID) return ESP_ERR_NOT_SUPPORTED;
    ESP_LOGI(TAG,"CAMERA_MODE sensor=0x%04x xclk=%d psram_free=%u largest=%u",
        sensor->id.PID,c.xclk_freq_hz,(unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),
        (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM));
    esp_camera_af_config_t af={};af.mode=ESP_CAMERA_AF_MODE_AUTO;af.timeout_ms=5000;
    af_available=esp_camera_af_init(sensor,&af)==ESP_OK;
    ESP_LOGI(TAG,"AF_INIT=%s",af_available?"PASS":"FAIL");
    return ESP_OK;
}
#endif
#ifndef IRIS_SECURITY_HARDENED
// Validate encoded dimensions rather than trusting metadata assigned by the driver.
static bool jpeg_size(const uint8_t *data,size_t length,int width,int height) {
    if(length<4||data[0]!=0xff||data[1]!=0xd8) return false;
    size_t pos=2;
    while(pos+4<=length) {
        if(data[pos++]!=0xff) return false;
        while(pos<length&&data[pos]==0xff) ++pos;
        if(pos>=length) return false;
        unsigned marker=data[pos++];
        if(marker==0xd9||marker==0xda) return false;
        if(marker==0x01||(marker>=0xd0&&marker<=0xd8)) continue;
        if(pos+2>length) return false;
        size_t segment=(data[pos]<<8)|data[pos+1];
        if(segment<2||segment>length-pos) return false;
        if(marker==0xc0||marker==0xc2) {
            if(segment<8) return false;
            return ((data[pos+3]<<8)|data[pos+4])==height&&((data[pos+5]<<8)|data[pos+6])==width;
        }
        pos+=segment;
    }
    return false;
}
static SemaphoreHandle_t camera_lock;
static IrisModel *network_model=nullptr;
static const IrisBuffers *work=nullptr;
static uint32_t session_id=0,next_id=0,capture_id=0;
static size_t shot_bytes=0;     // bytes of the retained /capture frame in work->shot_jpeg
static bool preview_ok=false;
struct Packet {uint8_t *data=nullptr;size_t size=0;uint32_t id=0;};
static esp_err_t fail_http(httpd_req_t *req,const char *code) {
    httpd_resp_set_status(req,"503 Service Unavailable");httpd_resp_set_type(req,"application/json");
    char message[180];snprintf(message,sizeof(message),"{\"error\":\"%s\"}",code);
    ESP_LOGW(TAG,"HTTP_ERROR=%s",code);return httpd_resp_sendstr(req,message);
}
static bool header_uint(httpd_req_t *req,const char *name,uint32_t &value) {
    char buffer[32];if(httpd_req_get_hdr_value_str(req,name,buffer,sizeof(buffer))!=ESP_OK) return false;
    char *end=nullptr;unsigned long parsed=strtoul(buffer,&end,10);
    if(!buffer[0]||*end||buffer[0]=='-') return false;
    value=(uint32_t)parsed;return true;
}
#ifdef IRIS_VIRTUAL_BOARD
static camera_fb_t *frame_get() {
    virtual_fb.buf=virtual_frame;virtual_fb.len=virtual_bytes;virtual_fb.width=WIDTH;virtual_fb.height=HEIGHT;virtual_fb.format=PIXFORMAT_JPEG;
    return virtual_bytes?&virtual_fb:nullptr;
}
static void frame_return(camera_fb_t *) {}
static constexpr int STREAM_PAUSE_MS=200;   // the same frame again: 5 per second is enough and spares the emulated CPU
#define IRIS_STATUS_VIRTUAL ",\"virtual_board\":true"   // the PC marks its shots VBOARD_
#else
static camera_fb_t *frame_get() {return esp_camera_fb_get();}
static void frame_return(camera_fb_t *fb) {esp_camera_fb_return(fb);}
static constexpr int STREAM_PAUSE_MS=5;
#define IRIS_STATUS_VIRTUAL ""
#endif
static bool copy_frame(Packet &packet,int w,int h,const char *&failure) {
    camera_fb_t *fb=frame_get();
    if(!fb) {failure="FRAME_TIMEOUT";return false;}
    size_t length=fb->len;bool eoi=false;
    for(size_t pad=0;pad<=64&&length>=pad+2;++pad) {
        if(fb->buf[length-pad-2]==0xff&&fb->buf[length-pad-1]==0xd9) {length-=pad;eoi=true;break;}
    }
    if(fb->format!=PIXFORMAT_JPEG||length>2*1024*1024||!eoi||!jpeg_size(fb->buf,length,w,h)) failure="JPEG_INVALID_OR_DIMENSIONS";
    else {
        packet.data=(uint8_t *)heap_caps_malloc(length,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
        if(!packet.data) failure="JPEG_COPY_MEMORY";
        else {memcpy(packet.data,fb->buf,length);packet.size=length;packet.id=++next_id;failure=nullptr;}
    }
    frame_return(fb);return packet.data!=nullptr;
}
static esp_err_t status_http(httpd_req_t *req) {
    if(xSemaphoreTake(camera_lock,pdMS_TO_TICKS(1000))!=pdTRUE) return fail_http(req,"CAMERA_BUSY");
    static char json[4096];
    snprintf(json,sizeof(json),"{\"protocol\":%d,\"application\":\"B4_A_FP32_NATIVE\",\"model_format\":\"fp32\",\"embedding_dtype\":\"float32\",\"embedding_dim\":%d,\"input_width\":%d,\"input_height\":%d,\"input_bytes\":%d,\"sheet_width\":%d,\"sheet_height\":%d,\"model_input_source\":\"rubber_sheet\",\"stage\":\"%s\",\"crop_revision\":\"%s\",\"transport\":\"wifi-mjpeg\"" IRIS_STATUS_VIRTUAL ",\"session\":%u,\"width\":%d,\"height\":%d,\"capture_width\":%d,\"capture_height\":%d,\"autofocus\":%s,\"ready\":%s,\"model_sha256\":\"%s\","
        "\"selftest\":{\"status\":\"%s\",\"code\":%d,\"decode_exact\":%s,\"geometry_error_px\":%.5f,\"sheet_mismatches\":%d,\"sheet_max_diff\":%d,\"decode_us\":%lld,\"detect_us\":%lld,\"unwrap_us\":%lld,\"preprocess_us\":%lld,\"inference_us\":%lld,"
        "\"embedding_cosine\":%.7f,\"embedding_max_diff\":%.3g,\"model_test\":{\"status\":\"%s\",\"cosine\":%.7f,\"max_diff\":%.3g,\"inference_us\":%lld}}}",
        IRIS_PROTOCOL,IRIS_OUTPUT_DIM,IRIS_MODEL_INPUT_WIDTH,IRIS_MODEL_INPUT_HEIGHT,IRIS_MODEL_INPUT_PIXELS,IRIS_SHEET_WIDTH,IRIS_SHEET_HEIGHT,IRIS_BOARD_STAGE,IRIS_CROP_REVISION,
        (unsigned)session_id,WIDTH,HEIGHT,WIDTH,HEIGHT,af_available?"true":"false",preview_ok?"true":"false",IRIS_MODEL_SHA256,
        iris_selftest.status,iris_selftest.code,iris_selftest.decode_exact?"true":"false",iris_selftest.geometry_error,iris_selftest.sheet_mismatches,iris_selftest.sheet_max_diff,
        (long long)iris_selftest.times.decode_us,(long long)iris_selftest.times.detect_us,(long long)iris_selftest.times.unwrap_us,(long long)iris_selftest.times.preprocess_us,(long long)iris_selftest.times.inference_us,
        iris_selftest.embedding_cosine,iris_selftest.embedding_max_diff,iris_model_test.status,iris_model_test.cosine,iris_model_test.max_diff,(long long)iris_model_test.inference_us);
    // Replace the closing brace with the memory report.
    size_t used=strlen(json)-1;
    const IrisMemoryReport &m=iris_memory;
    used+=snprintf(json+used,sizeof(json)-used,",\"memory\":{\"flash_bytes\":%u,\"app_bytes\":%u,\"partition_bytes\":%u,\"model_bytes\":%u,\"psram_total\":%u,\"internal_total\":%u,"
        "\"model_total_psram\":%u,\"model_total_internal\":%u,\"model_total_flash\":%u,\"model_variable_psram\":%u,\"model_variable_internal\":%u,"
        "\"model_parameter_psram\":%u,\"model_parameter_internal\":%u,\"model_parameter_flash\":%u,"
        "\"now\":{\"psram_free\":%u,\"psram_min_free\":%u,\"psram_largest\":%u,\"internal_free\":%u,\"internal_min_free\":%u},\"phases\":[",
        (unsigned)m.flash_bytes,(unsigned)m.app_bytes,(unsigned)m.partition_bytes,(unsigned)m.model_bytes,(unsigned)m.psram_total,(unsigned)m.internal_total,
        (unsigned)m.model_total_psram,(unsigned)m.model_total_internal,(unsigned)m.model_total_flash,(unsigned)m.model_variable_psram,(unsigned)m.model_variable_internal,
        (unsigned)m.model_parameter_psram,(unsigned)m.model_parameter_internal,(unsigned)m.model_parameter_flash,
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_SPIRAM),(unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM),
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT),(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
    for(int i=0;i<m.phase_count&&used<sizeof(json);++i) {
        const IrisMemoryPhase &p=m.phases[i];
        used+=snprintf(json+used,sizeof(json)-used,"%s{\"name\":\"%s\",\"psram_free\":%u,\"psram_min_free\":%u,\"psram_largest\":%u,\"internal_free\":%u,\"internal_min_free\":%u}",
            i?",":"",p.name,(unsigned)p.psram_free,(unsigned)p.psram_min_free,(unsigned)p.psram_largest,(unsigned)p.internal_free,(unsigned)p.internal_min_free);
    }
    if(used<sizeof(json)) snprintf(json+used,sizeof(json)-used,"]}}");
    xSemaphoreGive(camera_lock);httpd_resp_set_type(req,"application/json");return httpd_resp_sendstr(req,json);
}
static esp_err_t stream_http(httpd_req_t *req) {
    httpd_resp_set_type(req,"multipart/x-mixed-replace;boundary=irisframe");
    httpd_resp_set_hdr(req,"Cache-Control","no-store");
    while(true) {
        if(xSemaphoreTake(camera_lock,pdMS_TO_TICKS(1000))!=pdTRUE) {vTaskDelay(pdMS_TO_TICKS(20));continue;}
        Packet packet;const char *failure=nullptr;
        bool ok=preview_ok&&copy_frame(packet,WIDTH,HEIGHT,failure);
        xSemaphoreGive(camera_lock);
        if(!ok) {ESP_LOGW(TAG,"STREAM_FRAME=%s",failure?failure:"CAMERA_UNAVAILABLE");break;}
        char header[200];int count=snprintf(header,sizeof(header),"--irisframe\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\nX-Session: %u\r\nX-Frame: %u\r\n\r\n",(unsigned)packet.size,(unsigned)session_id,(unsigned)packet.id);
        esp_err_t result=httpd_resp_send_chunk(req,header,count);
        if(result==ESP_OK) result=httpd_resp_send_chunk(req,(char *)packet.data,packet.size);
        free(packet.data);
        if(result==ESP_OK) result=httpd_resp_send_chunk(req,"\r\n",2);
        if(result!=ESP_OK) break;
        vTaskDelay(pdMS_TO_TICKS(STREAM_PAUSE_MS));
    }
    return ESP_FAIL;
}
static esp_err_t capture_http(httpd_req_t *req) {
    uint32_t session=0;if(!header_uint(req,"X-Session",session)||session!=session_id) return fail_http(req,"SESSION_CHANGED");
    if(xSemaphoreTake(camera_lock,pdMS_TO_TICKS(5000))!=pdTRUE) return fail_http(req,"CAMERA_BUSY");
    const int64_t capture_start=esp_timer_get_time();
    capture_id=0;shot_bytes=0;Packet packet;const char *failure=nullptr;
    if(!preview_ok) {xSemaphoreGive(camera_lock);return fail_http(req,"CAMERA_UNAVAILABLE");}
    // Single framebuffer: discard any queued frame, then acquire a newly produced one.
    camera_fb_t *old=frame_get();
    if(!old) {xSemaphoreGive(camera_lock);return fail_http(req,"FRAME_TIMEOUT");}
    frame_return(old);
    for(int attempt=0;attempt<3&&!packet.data;++attempt) copy_frame(packet,WIDTH,HEIGHT,failure);
    if(!packet.data) {xSemaphoreGive(camera_lock);return fail_http(req,failure?failure:"CAPTURE_FAILED");}
    if(packet.size>IRIS_SHOT_JPEG_CAPACITY) {free(packet.data);xSemaphoreGive(camera_lock);return fail_http(req,"JPEG_TOO_LARGE");}
    // Keep the exact bytes sent to the PC: /infer decodes this frame on the board.
    memcpy(work->shot_jpeg,packet.data,packet.size);shot_bytes=packet.size;
    ESP_LOGI(TAG,"FAST_SHOT frame=%u bytes=%u acquire_us=%lld focus_check=skipped",(unsigned)packet.id,(unsigned)packet.size,(long long)(esp_timer_get_time()-capture_start));
    capture_id=packet.id;xSemaphoreGive(camera_lock);
    char id[24],session_text[24];snprintf(id,sizeof(id),"%u",(unsigned)packet.id);snprintf(session_text,sizeof(session_text),"%u",(unsigned)session_id);
    httpd_resp_set_type(req,"image/jpeg");httpd_resp_set_hdr(req,"Cache-Control","no-store");
    httpd_resp_set_hdr(req,"X-Frame",id);httpd_resp_set_hdr(req,"X-Session",session_text);httpd_resp_set_hdr(req,"X-Focus-Checked","0");
    esp_err_t result=httpd_resp_send(req,(char *)packet.data,packet.size);free(packet.data);return result;
}
#ifdef IRIS_CAMERA_TUNING
// Test builds only (-D IRIS_CAMERA_TUNING=ON): GET /camera?ae_level=-2&gainceiling=32&aec=1&aec_value=..&agc=1&agc_gain=..
// changes the OV5640 exposure settings at run time and returns what the sensor registers hold now.
// Values: ae_level -5..5 (AEC target), gainceiling raw 0x3A18 (16 = 1x, 0xF8 = 15.5x), aec/agc 1 = auto,
// aec_value exposure lines when aec=0, agc_gain 0..64 when agc=0. No pixels or vectors are involved.
static esp_err_t camera_http(httpd_req_t *req) {
    if(xSemaphoreTake(camera_lock,pdMS_TO_TICKS(5000))!=pdTRUE) return fail_http(req,"CAMERA_BUSY");
    sensor_t *s=esp_camera_sensor_get();
    if(!s) {xSemaphoreGive(camera_lock);return fail_http(req,"CAMERA_UNAVAILABLE");}
    char query[160]={},value[16];int failed=0;
    if(httpd_req_get_url_query_str(req,query,sizeof(query))==ESP_OK) {
        if(httpd_query_key_value(query,"aec",value,sizeof(value))==ESP_OK) failed|=s->set_exposure_ctrl(s,atoi(value));
        if(httpd_query_key_value(query,"agc",value,sizeof(value))==ESP_OK) failed|=s->set_gain_ctrl(s,atoi(value));
        if(httpd_query_key_value(query,"ae_level",value,sizeof(value))==ESP_OK) failed|=s->set_ae_level(s,atoi(value));
        if(httpd_query_key_value(query,"gainceiling",value,sizeof(value))==ESP_OK) failed|=s->set_gainceiling(s,(gainceiling_t)atoi(value));
        if(httpd_query_key_value(query,"aec_value",value,sizeof(value))==ESP_OK) failed|=s->set_aec_value(s,atoi(value));
        if(httpd_query_key_value(query,"agc_gain",value,sizeof(value))==ESP_OK) failed|=s->set_agc_gain(s,atoi(value));
    }
    const int manual=s->get_reg(s,0x3503,0xFF);
    const int exposure=((s->get_reg(s,0x3500,0xFF)&0x0F)<<12)|(s->get_reg(s,0x3501,0xFF)<<4)|(s->get_reg(s,0x3502,0xFF)>>4);
    const int gain=((s->get_reg(s,0x350A,0xFF)&0x03)<<8)|s->get_reg(s,0x350B,0xFF);
    const int ceiling=((s->get_reg(s,0x3A18,0xFF)&0x03)<<8)|s->get_reg(s,0x3A19,0xFF);
    const int vts=(s->get_reg(s,0x380E,0xFF)<<8)|s->get_reg(s,0x380F,0xFF);
    const int target_high=s->get_reg(s,0x3A0F,0xFF),target_low=s->get_reg(s,0x3A10,0xFF);
    const int average=s->get_reg(s,0x56A1,0xFF);   // AEC/AGC frame average luminance
    xSemaphoreGive(camera_lock);
    char json[320];
    snprintf(json,sizeof(json),"{\"ok\":%s,\"aec_auto\":%s,\"agc_auto\":%s,\"exposure_lines\":%d,\"max_lines\":%d,\"gain_x16\":%d,"
        "\"gainceiling_x16\":%d,\"target_high\":%d,\"target_low\":%d,\"frame_average\":%d}",
        failed?"false":"true",(manual&1)?"false":"true",(manual&2)?"false":"true",exposure,vts,gain,ceiling,target_high,target_low,average);
    ESP_LOGI(TAG,"CAMERA_TUNING %s",json);
    httpd_resp_set_type(req,"application/json");return httpd_resp_sendstr(req,json);
}
#endif
#ifdef IRIS_VIRTUAL_BOARD
// Virtual board only: POST /virtual/frame with a 1024x768 baseline JPEG (at most 512 KiB) as the body.
// It becomes the camera frame for /stream, /capture and therefore /infer.
static esp_err_t virtual_frame_http(httpd_req_t *req) {
    const size_t length=req->content_len;
    if(length<4||length>IRIS_SHOT_JPEG_CAPACITY) return fail_http(req,"VIRTUAL_FRAME_SIZE");
    auto *data=(uint8_t *)heap_caps_malloc(length,MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT);
    if(!data) return fail_http(req,"VIRTUAL_FRAME_MEMORY");
    size_t got=0;
    while(got<length) {
        int n=httpd_req_recv(req,(char *)data+got,length-got);
        if(n==HTTPD_SOCK_ERR_TIMEOUT) continue;
        if(n<=0) {free(data);return ESP_FAIL;}
        got+=n;
    }
    if(data[length-2]!=0xff||data[length-1]!=0xd9||!jpeg_size(data,length,WIDTH,HEIGHT)) {free(data);return fail_http(req,"VIRTUAL_FRAME_NOT_1024x768_JPEG");}
    if(xSemaphoreTake(camera_lock,pdMS_TO_TICKS(5000))!=pdTRUE) {free(data);return fail_http(req,"CAMERA_BUSY");}
    memcpy(virtual_frame,data,length);virtual_bytes=length;
    xSemaphoreGive(camera_lock);free(data);
    ESP_LOGI(TAG,"VIRTUAL_FRAME bytes=%u",(unsigned)length);
    char json[64];snprintf(json,sizeof(json),"{\"ok\":true,\"bytes\":%u}",(unsigned)length);
    httpd_resp_set_type(req,"application/json");return httpd_resp_sendstr(req,json);
}
static void virtual_got_ip(void *,esp_event_base_t,int32_t,void *data) {
    const auto *event=static_cast<const ip_event_got_ip_t *>(data);
    ESP_LOGI(TAG,"VIRTUAL_NET ip=" IPSTR " (QEMU user network)",IP2STR(&event->ip_info.ip));
#ifdef IRIS_V10
    // Public DNS, so the ts.net names resolve to the Funnel ingress (not the host's tailnet resolver).
    esp_netif_dns_info_t dns={};dns.ip.type=ESP_IPADDR_TYPE_V4;dns.ip.u_addr.ip4.addr=ESP_IP4TOADDR(1,1,1,1);
    esp_netif_set_dns_info(event->esp_netif,ESP_NETIF_DNS_MAIN,&dns);
    ESP_LOGW(TAG,"V10 lab image: DNS 1.1.1.1, POST /v10/auth and /v10/enroll use the last /infer embedding");
#endif
}
// QEMU openeth Ethernet with DHCP from QEMU's user network, in place of the Wi-Fi access point.
static void start_virtual_ethernet() {
    esp_err_t result=nvs_flash_init();
    if(result==ESP_ERR_NVS_NO_FREE_PAGES||result==ESP_ERR_NVS_NEW_VERSION_FOUND) {ESP_ERROR_CHECK(nvs_flash_erase());result=nvs_flash_init();}
    ESP_ERROR_CHECK(result);ESP_ERROR_CHECK(esp_netif_init());ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_config_t netif_config=ESP_NETIF_DEFAULT_ETH();esp_netif_t *netif=esp_netif_new(&netif_config);
    eth_mac_config_t mac_config=ETH_MAC_DEFAULT_CONFIG();eth_phy_config_t phy_config=ETH_PHY_DEFAULT_CONFIG();
    phy_config.autonego_timeout_ms=100;
    esp_eth_mac_t *mac=esp_eth_mac_new_openeth(&mac_config);esp_eth_phy_t *phy=esp_eth_phy_new_dp83848(&phy_config);
    esp_eth_config_t eth_config=ETH_DEFAULT_CONFIG(mac,phy);esp_eth_handle_t eth=nullptr;
    ESP_ERROR_CHECK(esp_eth_driver_install(&eth_config,&eth));
    ESP_ERROR_CHECK(esp_netif_attach(netif,esp_eth_new_netif_glue(eth)));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT,IP_EVENT_ETH_GOT_IP,virtual_got_ip,nullptr));
    ESP_ERROR_CHECK(esp_eth_start(eth));
}
#endif
// SHOT inference. The request carries no pixels: the board decodes the frame it
// returned from /capture, finds the iris inside X-Search-Roi (display coordinates),
// unwraps it to the Rubber Sheet and feeds only that sheet to the model.
static esp_err_t infer_http(httpd_req_t *req) {
    uint32_t session=0,id=0;Roi roi={};char roi_text[96],extra;
    if(req->content_len!=0||!header_uint(req,"X-Session",session)||!header_uint(req,"X-Frame",id)||
       httpd_req_get_hdr_value_str(req,"X-Search-Roi",roi_text,sizeof(roi_text))!=ESP_OK||sscanf(roi_text,"%d,%d,%d,%d%c",&roi.x,&roi.y,&roi.w,&roi.h,&extra)!=4||!valid_search(roi))
        return fail_http(req,"INVALID_INPUT");
    if(xSemaphoreTake(camera_lock,pdMS_TO_TICKS(5000))!=pdTRUE) return fail_http(req,"CAMERA_BUSY");
    if(session!=session_id||!id||id!=capture_id||!shot_bytes) {xSemaphoreGive(camera_lock);return fail_http(req,"STALE_CAPTURE");}
    capture_id=0;      // one inference per captured frame
    const int search[4]={roi.x,roi.y,roi.w,roi.h};
    IrisGeometry g={};int valid=0;IrisStageTimes t;
    const int code=iris_extract(*network_model,*work,work->shot_jpeg,shot_bytes,search,g,valid,t);
    shot_bytes=0;
    ESP_LOGI(TAG,"SHOT frame=%u code=%d decode_us=%lld detect_us=%lld unwrap_us=%lld preprocess_us=%lld inference_us=%lld",(unsigned)id,code,
        (long long)t.decode_us,(long long)t.detect_us,(long long)t.unwrap_us,(long long)t.preprocess_us,(long long)t.inference_us);
    static char json[5120];
    if(code==0||code==-32) {
        // No reliable iris boundary: nothing was unwrapped and the model did not run.
        snprintf(json,sizeof(json),"{\"session\":%u,\"id\":%u,\"detected\":false,\"reason\":\"%s\",\"search_roi\":[%d,%d,%d,%d],\"decode_us\":%lld,\"detect_us\":%lld}",
            (unsigned)session_id,(unsigned)id,code==0?"uncertain":"invalid_geometry",roi.x,roi.y,roi.w,roi.h,(long long)t.decode_us,(long long)t.detect_us);
        xSemaphoreGive(camera_lock);httpd_resp_set_type(req,"application/json");return httpd_resp_sendstr(req,json);
    }
    if(code<0) {
        xSemaphoreGive(camera_lock);
        return fail_http(req,code>-20?"JPEG_DECODE_FAILED":code==-20?"INVALID_SEARCH_AREA":code>-40?"UNWRAP_FAILED":code==-40?"PREPROCESS_FAILED":"MODEL_FAILED");
    }
    const float *out=network_model->output();
#ifdef IRIS_V10
    iris_v10_virtual_note_embedding(out);   // QEMU V10 image: kept for one POST /v10/auth|enroll
#endif
    int used=snprintf(json,sizeof(json),"{\"session\":%u,\"id\":%u,\"detected\":true,\"search_roi\":[%d,%d,%d,%d],"
        "\"detection\":{\"cx\":%.17g,\"cy\":%.17g,\"pupil_radius\":%.17g,\"rx\":%.17g,\"ry\":%.17g,\"angle\":%.17g,\"confidence\":%.17g,\"roi\":[%d,%d,%d,%d]},"
        "\"valid_pixels\":%d,\"decode_us\":%lld,\"detect_us\":%lld,\"unwrap_us\":%lld,\"preprocess_us\":%lld,\"inference_us\":%lld,\"psram_free\":%u,"
        "\"psram_min_free\":%u,\"internal_free\":%u,\"internal_min_free\":%u,"
        "\"model_input_source\":\"rubber_sheet\",\"stage\":\"%s\",\"crop_revision\":\"%s\",\"embedding_dtype\":\"float32\",\"embedding\":[",
        (unsigned)session_id,(unsigned)id,roi.x,roi.y,roi.w,roi.h,
        g.cx,g.cy,g.pupil_radius,g.rx,g.ry,g.angle,g.confidence,g.roi_x,g.roi_y,g.roi_w,g.roi_h,
        valid,(long long)t.decode_us,(long long)t.detect_us,(long long)t.unwrap_us,(long long)t.preprocess_us,(long long)t.inference_us,
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_SPIRAM),
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT),(unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT),
        IRIS_BOARD_STAGE,IRIS_CROP_REVISION);
    // %.9g round-trips every FP32 value exactly.
    for(int i=0;i<IRIS_OUTPUT_DIM;++i) used+=snprintf(json+used,sizeof(json)-used,"%s%.9g",i?",":"",(double)out[i]);
    used+=snprintf(json+used,sizeof(json)-used,"],\"sheet_gray8\":\"");
    // The native sheet is the input. Encode it once while holding the camera lock.
    char *sheet=base64(work->sheet,IRIS_SHEET_BYTES),*mask=base64(work->mask,IRIS_MASK_BYTES);
    xSemaphoreGive(camera_lock);
    if(!sheet||!mask) {free(sheet);free(mask);return fail_http(req,"OUTPUT_MEMORY");}
    httpd_resp_set_type(req,"application/json");esp_err_t result=httpd_resp_send_chunk(req,json,used);
    if(result==ESP_OK) result=httpd_resp_send_chunk(req,sheet,strlen(sheet));
    static const char mask_key[]="\",\"mask_bits\":\"";
    if(result==ESP_OK) result=httpd_resp_send_chunk(req,mask_key,sizeof(mask_key)-1);
    if(result==ESP_OK) result=httpd_resp_send_chunk(req,mask,strlen(mask));
    free(sheet);free(mask);
    if(result==ESP_OK) result=httpd_resp_send_chunk(req,"\"}",2);
    if(result==ESP_OK) result=httpd_resp_send_chunk(req,nullptr,0);
    return result;
}
static void register_route(httpd_handle_t server,const char *uri,httpd_method_t method,esp_err_t (*handler)(httpd_req_t *)) {
    httpd_uri_t route={};route.uri=uri;route.method=method;route.handler=handler;ESP_ERROR_CHECK(httpd_register_uri_handler(server,&route));
}
static void start_wifi_ap(bool recover_demo_nvs) {
    esp_err_t result=nvs_flash_init();
    if(recover_demo_nvs && (result==ESP_ERR_NVS_NO_FREE_PAGES||result==ESP_ERR_NVS_NEW_VERSION_FOUND)) {ESP_ERROR_CHECK(nvs_flash_erase());result=nvs_flash_init();}
    ESP_ERROR_CHECK(result);ESP_ERROR_CHECK(esp_netif_init());ESP_ERROR_CHECK(esp_event_loop_create_default());
    ESP_ERROR_CHECK(esp_netif_create_default_wifi_ap()?ESP_OK:ESP_FAIL);
    wifi_init_config_t wifi_init=WIFI_INIT_CONFIG_DEFAULT();ESP_ERROR_CHECK(esp_wifi_init(&wifi_init));
    wifi_config_t wifi={};strncpy((char *)wifi.ap.ssid,IRIS_WIFI_SSID,sizeof(wifi.ap.ssid));
    strncpy((char *)wifi.ap.password,IRIS_WIFI_PASSWORD,sizeof(wifi.ap.password));wifi.ap.ssid_len=strlen(IRIS_WIFI_SSID);
    wifi.ap.channel=6;wifi.ap.max_connection=1;wifi.ap.authmode=WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP,&wifi));ESP_ERROR_CHECK(esp_wifi_start());
}

#ifdef IRIS_SECURITY_RADIO_LAB
void iris_start_lab_camera_radio()
{
    ESP_ERROR_CHECK(init_camera());
    start_wifi_ap(false);
    ESP_LOGI(TAG, "IRIS_CAMERA_LAB ready=1 autofocus=%d raw_http=off", af_available);
}
#endif

void iris_camera_loop(IrisModel &model,const IrisBuffers &buffers) {
    network_model=&model;work=&buffers;camera_lock=xSemaphoreCreateMutex();ESP_ERROR_CHECK(camera_lock?ESP_OK:ESP_ERR_NO_MEM);
    session_id=esp_random();preview_ok=init_camera()==ESP_OK&&af_available;
#ifdef IRIS_VIRTUAL_BOARD
    start_virtual_ethernet();
#else
    start_wifi_ap(true);
#endif
    httpd_config_t config=HTTPD_DEFAULT_CONFIG();config.server_port=80;config.stack_size=16384;config.recv_wait_timeout=10;config.send_wait_timeout=10;config.max_uri_handlers=7;
    httpd_handle_t control=nullptr;ESP_ERROR_CHECK(httpd_start(&control,&config));
    register_route(control,"/status",HTTP_GET,status_http);register_route(control,"/capture",HTTP_POST,capture_http);register_route(control,"/infer",HTTP_POST,infer_http);
#ifdef IRIS_VIRTUAL_BOARD
    register_route(control,"/virtual/frame",HTTP_POST,virtual_frame_http);
#endif
#ifdef IRIS_V10
    register_route(control,"/v10/auth",HTTP_POST,iris_v10_virtual_http);
    register_route(control,"/v10/enroll",HTTP_POST,iris_v10_virtual_http);
#endif
#ifdef IRIS_CAMERA_TUNING
    register_route(control,"/camera",HTTP_GET,camera_http);
    ESP_LOGW(TAG,"CAMERA_TUNING endpoint on (test build)");
#endif
    config.server_port=81;config.ctrl_port+=1;config.stack_size=6144;httpd_handle_t stream=nullptr;
    ESP_ERROR_CHECK(httpd_start(&stream,&config));register_route(stream,"/stream",HTTP_GET,stream_http);
#ifdef IRIS_VIRTUAL_BOARD
    ESP_LOGW(TAG,"VIRTUAL_BOARD_READY control=port 80 stream=port 81 upload=POST /virtual/frame protocol=%d model_input=rubber_sheet (QEMU, no camera or radio)",IRIS_PROTOCOL);
#else
    ESP_LOGI(TAG,"WIFI_READY SSID=%s control=http://192.168.4.1 stream=http://192.168.4.1:81/stream protocol=%d model_input=rubber_sheet",IRIS_WIFI_SSID,IRIS_PROTOCOL);
#endif
    while(true) vTaskDelay(pdMS_TO_TICKS(1000));
}
#endif  // !IRIS_SECURITY_HARDENED

#ifdef IRIS_SECURITY_HARDENED
#include "iris_security.h"
// Hardened device path: no HTTP server, no access point and no listening socket.
// Wi-Fi runs as an unconnected station only so the RF entropy source is active.
// The single camera frame buffer is parked between requests: the application
// holds it after zeroing, so the driver cannot store a newer frame in it.
// Capture is also paused and the driver's internal DMA ring is cleared, so no
// partial JPEG data keeps arriving in internal RAM between requests.
static camera_fb_t *parked=nullptr;
static size_t dma_scrubbed=0;
static constexpr size_t CAMERA_FB_BYTES=512*1024;   // equals jpeg_buffer_size above

esp_err_t iris_hardened_radio_start(bool *entropy_active)
{
    if(entropy_active) *entropy_active=false;
    esp_err_t rc=init_camera();
    if(rc!=ESP_OK) return rc;
    parked=esp_camera_fb_get();
    if(!parked) return ESP_ERR_TIMEOUT;
    iris_secure_clear(parked->buf,CAMERA_FB_BYTES);
    rc=esp_camera_capture_pause(&dma_scrubbed);
    if(rc==ESP_OK) rc=nvs_flash_init();
    if(rc==ESP_OK) rc=esp_netif_init();
    if(rc==ESP_OK) rc=esp_event_loop_create_default();
    if(rc==ESP_OK&&!esp_netif_create_default_wifi_sta()) rc=ESP_FAIL;
    wifi_init_config_t wifi_init=WIFI_INIT_CONFIG_DEFAULT();
    if(rc==ESP_OK) rc=esp_wifi_init(&wifi_init);
    if(rc==ESP_OK) rc=esp_wifi_set_storage(WIFI_STORAGE_RAM);
    if(rc==ESP_OK) rc=esp_wifi_set_mode(WIFI_MODE_STA);
    if(rc==ESP_OK) rc=esp_wifi_start();
    if(rc==ESP_OK&&entropy_active) *entropy_active=true;
    ESP_LOGW(TAG,"IRIS_HARDENED_RADIO camera=1 autofocus=%d wifi=station_unconnected ap=0 http=0 rc=%s",af_available,esp_err_to_name(rc));
    return rc;
}

// Release the parked buffer and wait for a frame that starts after this call.
// The first frames after a resume can be partial (the DMA restarts mid-frame) or
// under-exposed: on 2026-12-02 the worn eye was never found in them, while the demo
// SHOT, which drops a queued frame first, found it. Drop them the same way. They land
// in the same single buffer, which the next frame overwrites and park() zeroes.
static constexpr int FRESH_DISCARD_FRAMES=2;
camera_fb_t *iris_camera_take_fresh()
{
    if(esp_camera_capture_resume()!=ESP_OK) return nullptr;
    if(parked) {esp_camera_fb_return(parked);parked=nullptr;}
    for(int i=0;i<FRESH_DISCARD_FRAMES;++i) {
        camera_fb_t *old=esp_camera_fb_get();
        if(!old) return nullptr;
        esp_camera_fb_return(old);
    }
    return esp_camera_fb_get();
}

// Zero the whole frame buffer while holding it, then keep holding it.
void iris_camera_park(camera_fb_t *frame)
{
    if(!frame&&!parked) frame=esp_camera_fb_get();
    if(!frame) return;
    iris_secure_clear(frame->buf,CAMERA_FB_BYTES);
    parked=frame;
    esp_camera_capture_pause(&dma_scrubbed);
}

size_t iris_camera_dma_scrubbed() { return dma_scrubbed; }

const uint8_t *iris_camera_parked(size_t *bytes)
{
    *bytes=parked?CAMERA_FB_BYTES:0;
    return parked?parked->buf:nullptr;
}
#endif

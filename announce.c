#include <arpa/inet.h>
#include <dns_sd.h>
#include <net/if.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int failed, registered;

static void record_reply(DNSServiceRef, DNSRecordRef, DNSServiceFlags,
                         DNSServiceErrorType error, void *) {
    if (error) failed = error;
    else if (++registered == 2) { puts("OK"); fflush(stdout); }
}

static void service_reply(DNSServiceRef, DNSServiceFlags, DNSServiceErrorType error,
                          const char *, const char *, const char *, void *) {
    if (error) failed = error;
    else if (++registered == 2) { puts("OK"); fflush(stdout); }
}

int main(int argc, char **argv) {
    if (argc < 7) return 1;
    unsigned index = if_nametoindex(argv[1]);
    struct in_addr ip;
    DNSServiceRef conn, service;
    DNSRecordRef record;
    if (!index || !inet_pton(AF_INET, argv[2], &ip) || DNSServiceCreateConnection(&conn)) return 1;
    if (DNSServiceRegisterRecord(conn, &record, kDNSServiceFlagsUnique, index, argv[3],
                                 kDNSServiceType_A, kDNSServiceClass_IN, sizeof(ip), &ip,
                                 120, record_reply, NULL)) return 1;
    TXTRecordRef txt;
    TXTRecordCreate(&txt, 0, NULL);
    for (int i = 6; i < argc; ++i) {
        char *value = strchr(argv[i], '=');
        if (!value) return 1;
        *value++ = 0;
        if (strlen(value) > 255 || TXTRecordSetValue(&txt, argv[i], strlen(value), value)) return 1;
    }
    if (DNSServiceRegister(&service, kDNSServiceFlagsNoAutoRename, index, argv[4],
                           "_ipp._tcp,_universal", "local.", argv[3], htons(atoi(argv[5])),
                           TXTRecordGetLength(&txt), TXTRecordGetBytesPtr(&txt), service_reply, NULL)) return 1;
    TXTRecordDeallocate(&txt);
    struct pollfd fds[] = {{0, POLLIN, 0}, {DNSServiceRefSockFD(conn), POLLIN, 0},
                           {DNSServiceRefSockFD(service), POLLIN, 0}};
    // 부모 프로세스가 강제 종료되면 표준 입력이 닫힌다.
    while (!failed && poll(fds, 3, -1) > 0 && !fds[0].revents) {
        if (fds[1].revents && DNSServiceProcessResult(conn)) break;
        if (fds[2].revents && DNSServiceProcessResult(service)) break;
    }
    DNSServiceRefDeallocate(service);
    DNSServiceRefDeallocate(conn);
    return failed != 0;
}

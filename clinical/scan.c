// Private one-shot scanner. Exit 0 only after reading every file without a match.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct token {
    struct token *next;
    size_t size;
    unsigned char bytes[];
} Token;

static Token *buckets[1 << 20], *small[1 << 16];

static unsigned bucket(const unsigned char *p) {
    uint64_t prefix;
    memcpy(&prefix, p, sizeof prefix);
    return (prefix * UINT64_C(11400714819323198485)) >> 44;
}

static unsigned short_bucket(const unsigned char *p) {
    uint32_t prefix;
    memcpy(&prefix, p, sizeof prefix);
    return (prefix * UINT32_C(2654435761)) >> 16;
}

static size_t length(void) {
    unsigned char b[4];
    if (fread(b, 1, 4, stdin) != 4) exit(2);
    return (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
}

static int matches(Token *t, const unsigned char *p, size_t available) {
    for (; t; t = t->next)
        if (t->size <= available && !memcmp(p, t->bytes, t->size)) return 1;
    return 0;
}

int main(int argc, char **argv) {
    size_t count = length(), longest = 0;
    if (!count || argc < 2) return 2;
    for (size_t i = 0; i < count; ++i) {
        size_t n = length();
        if (n < 4 || n > SIZE_MAX - sizeof(Token)) return 2;
        Token *t = malloc(sizeof(Token) + n);
        if (!t || fread(t->bytes, 1, n, stdin) != n) return 2;
        t->size = n;
        Token **head = n < 8 ? &small[short_bucket(t->bytes)] : &buckets[bucket(t->bytes)];
        t->next = *head;
        *head = t;
        if (n > longest) longest = n;
    }
    if (getchar() != EOF || ferror(stdin)) return 2;

    const size_t block = 1 << 20;
    if (longest > SIZE_MAX - block) return 2;
    unsigned char *buf = malloc(block + longest);
    if (!buf) return 2;
    for (int i = 1; i < argc; ++i) {
        FILE *file = fopen(argv[i], "rb");
        if (!file) return 2;
        size_t carry = 0;
        for (;;) {
            size_t n = fread(buf + carry, 1, block, file);
            if (ferror(file) || (n < block && !feof(file))) return 2;
            size_t total = carry + n;
            // Defer starts that might need bytes from the next block.
            size_t end = feof(file) ? total : (total < longest ? 0 : total - longest + 1);
            int found = 0;
            #pragma omp parallel for reduction(|:found) num_threads(4) if(end >= 65536)
            for (size_t j = 0; j < end; ++j) {
                size_t left = total - j;
                const unsigned char *p = buf + j;
                if (left >= 4) found |= matches(small[short_bucket(p)], p, left);
                if (left >= 8) found |= matches(buckets[bucket(p)], p, left);
            }
            if (found) return 1;
            if (feof(file)) break;
            carry = total - end;
            memmove(buf, buf + end, carry);
        }
        if (fclose(file)) return 2;
    }
    return 0;
}

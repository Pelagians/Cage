#include <stdio.h>

int main(int argc, char **argv)
{
    FILE *stream;

    if (argc != 4)
        return 2;
    if (argv[1][0] != '-') {
        stream = fopen(argv[1], "rb");
        if (!stream)
            return 3;
        if (fgetc(stream) == EOF || fclose(stream))
            return 4;
    }
    stream = fopen(argv[2], "wb");
    if (!stream)
        return 5;
    if (fputs(argv[3], stream) == EOF || fclose(stream))
        return 6;
    return 0;
}

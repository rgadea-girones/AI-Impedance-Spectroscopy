#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <string>
#include <vector>
#include <sys/mman.h>
#include <fcntl.h>
#include <unistd.h>

constexpr off_t FPGA_BASE = 0x40210000;
constexpr size_t FPGA_MAP_SIZE = 0x1000;
constexpr double ESCALA_INCREMENTO = 4294967296.0; // 2^32
constexpr uint32_t MAX_INCREMENTO = (1u << 26) - 1;
constexpr uint32_t RELLENO = 34360000u;

// Los limites inferiores pertenecen a la nueva decada; 1 MHz es inclusivo.
bool codificar_frecuencia(double frecuencia, double fm, uint32_t& palabra) {
    if (!std::isfinite(frecuencia) || frecuencia < 10.0 || frecuencia > 1000000.0) {
        std::cerr << "frecuencia fuera del rango codificable [10 Hz, 1 MHz]: "
                  << frecuencia << " Hz\n";
        return false;
    }

    uint32_t decada = 0;
    /*
    if (frecuencia >= 100000.0) decada = 4;
    else if (frecuencia >= 10000.0) decada = 3;
    else if (frecuencia >= 1000.0) decada = 2;
    else if (frecuencia >= 100.0) decada = 1;
*/
    if (frecuencia <=100) decada = 0; // 10-100 Hz
    else if (frecuencia <= 1000) decada = 1; // 100-1000 Hz
    else if (frecuencia <= 10000) decada = 2; // 1k-10k Hz
    else if (frecuencia <= 100000) decada = 3; // 10k-100k Hz
    else decada = 4; // 100k-1M Hz

    double incremento = frecuencia * ESCALA_INCREMENTO / fm;
    if (!std::isfinite(incremento) || incremento < 0.0 ||
        incremento >= static_cast<double>(MAX_INCREMENTO) + 1.0) {
        std::cerr << "incremento no representable en 26 bits para "
                  << frecuencia << " Hz\n";
        return false;
    }

    palabra = (decada << 29) | static_cast<uint32_t>(incremento);
    return true;
}

bool construir_tabla(double f1, double f2, int modo, int num_puntos, double fm,
                     bool sweep_on, std::vector<uint32_t>& tabla, size_t& validas) {
    if (!std::isfinite(f1) || !std::isfinite(f2) || !std::isfinite(fm) ||
        num_puntos < 2 || f1 <= 0.0 || f2 <= 0.0 || fm <= 0.0 ||
        (modo != 0 && modo != 1)) {
        std::cerr << "argumentos invalidos\n";
        return false;
    }

    double count_log = (std::log10(f2) - std::log10(f1)) * num_puntos;
    if (modo == 1 && count_log > std::numeric_limits<int>::max()) {
        std::cerr << "numero de frecuencias demasiado grande\n";
        return false;
    }
    int count = modo == 0 ? num_puntos : (count_log < 2.0 ? 2 : static_cast<int>(count_log));

    std::vector<uint32_t> palabras;
    double log0 = std::log10(f1), log1 = std::log10(f2);
    for (int i = 0; i < count; ++i) {
        double proporcion = static_cast<double>(i) / (count - 1);
        double frecuencia;
        if (i == 0) frecuencia = f1;
        else if (i == count - 1) frecuencia = f2;
        else if (modo == 0) frecuencia = f1 + (f2 - f1) * proporcion;
        else frecuencia = std::pow(10.0, log0 + (log1 - log0) * proporcion);

        // Se conserva el filtro del programa original.
        if (frecuencia > 40.0) {
            uint32_t palabra;
            if (!codificar_frecuencia(frecuencia, fm, palabra)) return false;
            palabras.push_back(palabra);
        }
    }

    validas = palabras.size();
    if (sweep_on && validas > 256) {
        std::cerr << "demasiadas frecuencias para el barrido de 512 posiciones: "
                  << validas << " (maximo 256)\n";
        return false;
    }

    // El relleno mantiene exactamente la palabra del programa original.
    tabla.assign(sweep_on ? 512 : 256, RELLENO);
    size_t copiadas = std::min(tabla.size(), palabras.size());
    std::copy_n(palabras.begin(), copiadas, tabla.begin());
    if (sweep_on) {
        std::reverse_copy(palabras.begin(), palabras.end(), tabla.begin() + validas);
    }
    return true;
}

int main(int argc, char** argv) {
    if (argc != 7 && argc != 8) {
        std::cerr << "uso: " << argv[0] << " f1 f2 modo num_puntos fm sweep [dry]\n"
                  << "  modo: 0=lineal, 1=log\n"
                  << "  sweep: on/off (on=512 con inc1+flip, off=256)\n"
                  << "  dry: imprime la tabla sin escribir en la FPGA\n";
        return 1;
    }
    bool dry = (argc == 8 && std::string(argv[7]) == "dry");

    double f1 = std::atof(argv[1]);
    double f2 = std::atof(argv[2]);
    int modo = std::atoi(argv[3]);
    int num_puntos = std::atoi(argv[4]);
    double fm = std::atof(argv[5]);
    std::string sweep_str = argv[6];
    if (sweep_str != "on" && sweep_str != "off") {
        std::cerr << "sweep debe ser on u off\n";
        return 2;
    }

    std::vector<uint32_t> tabla;
    size_t validas = 0;
    if (!construir_tabla(f1, f2, modo, num_puntos, fm, sweep_str == "on",
                         tabla, validas)) {
        return 2;
    }

    if (dry) {
        std::printf("idx palabra_hex decada incremento freq_Hz\n");
        for (size_t i = 0; i < tabla.size(); ++i) {
            uint32_t inc = tabla[i] & MAX_INCREMENTO;
            std::printf("%zu 0x%08X %u %u %.3f\n", i, tabla[i], tabla[i] >> 29,
                        inc, inc * fm / ESCALA_INCREMENTO);
        }
        return 0;
    }

    int fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd < 0) { perror("open /dev/mem"); return 3; }
    void* map = mmap(nullptr, FPGA_MAP_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, FPGA_BASE);
    if (map == MAP_FAILED) { perror("mmap"); close(fd); return 4; }
    volatile uint32_t* ptr = reinterpret_cast<volatile uint32_t*>(map);

    for (size_t i = 0; i < tabla.size(); ++i) {
        ptr[i] = tabla[i];
    }

    msync(map, FPGA_MAP_SIZE, MS_SYNC);
    __sync_synchronize();
    usleep(100000);

    size_t mismatches = 0, zeros = 0, first_bad = 0;
    for (size_t i = 0; i < tabla.size(); ++i) {
        uint32_t leido = ptr[i];
        if (leido == 0) ++zeros;
        if (leido != tabla[i]) {
            if (mismatches == 0) first_bad = i;
            ++mismatches;
        }
    }

    munmap(map, FPGA_MAP_SIZE);
    close(fd);
    if (mismatches > 0) {
        std::cout << "ERROR verificacion: " << mismatches << " discrepancias (primera en indice "
                  << first_bad << "), ceros=" << zeros << "\n";
        return 5;
    }
    std::cout << "OK\nentradas=" << tabla.size() << " validas=" << validas
              << " ceros=" << zeros << "\n";
    return 0;
}

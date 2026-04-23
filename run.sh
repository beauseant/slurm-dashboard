#!/bin/bash
#SBATCH --job-name=test_5090
#SBATCH --nodes=1
#SBATCH --nodelist=kumo04        # Forzamos el nodo nuevo
#SBATCH --gres=gpu:RTX5090:2     # Pedimos las 2 GPUs
#SBATCH --output=resultado_gpu_%j.log

echo "Cargando test en el nodo: $HOSTNAME"
echo "--------------------------------------"

# 1. Ver qué variables de entorno de Slurm tenemos
echo "GPUs asignadas por Slurm (ID lógico): $CUDA_VISIBLE_DEVICES"

# 2. Ver si NVIDIA detecta ambas bajo la gestión de Slurm
nvidia-smi --query-gpu=name,index --format=csv

echo "--------------------------------------"
echo "Prueba finalizada."
